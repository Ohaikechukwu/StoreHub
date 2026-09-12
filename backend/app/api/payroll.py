"""Nigerian payroll, employee-loan, and statutory-remittance API."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, current_actor
from app.db.session import get_db
from app.models.organization import Employee
from app.models.payroll import (
    EmployeeCompensation,
    EmployeeLoan,
    EmployeeLoanInstallment,
    NigerianPayrollPolicy,
    PayrollRemittance,
    PayrollRun,
    PayrollRunLine,
)
from app.schemas.payroll import (
    EmployeeCompensationCreate,
    EmployeeLoanCreate,
    EmployeeLoanIssue,
    JournalReversalCreate,
    NigerianPayrollPolicyCreate,
    PayrollPaymentCreate,
    PayrollRemittancePaymentCreate,
    PayrollRunCreate,
)
from app.services.audit import audit
from app.services.payroll import (
    approve_payroll_run,
    create_employee_loan,
    create_payroll_run,
    create_policy,
    issue_employee_loan,
    pay_payroll_remittance,
    pay_payroll_run,
    post_payroll_run,
    reverse_payroll_run,
    serialize_compensation,
    serialize_loan,
    serialize_policy,
    serialize_run,
    upsert_compensation,
)

router = APIRouter(prefix="/payroll", tags=["payroll"])


def _error(error: ValueError) -> HTTPException:
    return HTTPException(409, str(error))


@router.get("/employees")
async def payroll_employees(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    """A payroll-safe staff list that does not expose login or security data."""
    await authorize(db, actor, "payroll.read")
    employees = (await db.scalars(select(Employee).where(
        Employee.tenant_id == actor.tenant_id, Employee.active.is_(True)).order_by(Employee.name))).all()
    return [{"id": str(employee.id), "employee_number": employee.employee_number, "name": employee.name,
             "department": employee.department, "employment_status": employee.employment_status}
            for employee in employees]


@router.get("/policies")
async def list_policies(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.read")
    records = (await db.scalars(select(NigerianPayrollPolicy).where(
        NigerianPayrollPolicy.tenant_id == actor.tenant_id).order_by(
        NigerianPayrollPolicy.effective_from.desc()))).all()
    return [serialize_policy(record) for record in records]


@router.post("/policies")
async def add_policy(data: NigerianPayrollPolicyCreate, actor: CurrentActor = Depends(current_actor),
                     db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.manage")
    try:
        policy = await create_policy(db, actor.tenant_id, data.model_dump(mode="json"))
    except ValueError as error:
        raise _error(error) from error
    await audit(db, actor.tenant_id, "payroll.policy_created", "nigerian_payroll_policy", str(policy.id),
                {"name": policy.name, "effective_from": policy.effective_from.isoformat()}, str(actor.user_id))
    await db.commit()
    return serialize_policy(policy)


@router.get("/compensations")
async def list_compensations(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.read")
    records = (await db.scalars(select(EmployeeCompensation).where(
        EmployeeCompensation.tenant_id == actor.tenant_id).order_by(
        EmployeeCompensation.effective_from.desc()))).all()
    employees = {item.id: item for item in (await db.scalars(select(Employee).where(
        Employee.tenant_id == actor.tenant_id))).all()}
    return [{**serialize_compensation(record), "employee_name": employees.get(record.employee_id).name
             if employees.get(record.employee_id) else "Unknown employee"} for record in records]


@router.post("/compensations")
async def add_compensation(data: EmployeeCompensationCreate, actor: CurrentActor = Depends(current_actor),
                           db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.manage")
    try:
        record = await upsert_compensation(db, actor.tenant_id, data.model_dump(mode="json"))
    except ValueError as error:
        raise _error(error) from error
    await audit(db, actor.tenant_id, "payroll.compensation_created", "employee_compensation", str(record.id),
                {"employee_id": str(record.employee_id), "effective_from": record.effective_from.isoformat(),
                 "basic_salary": str(record.basic_salary)}, str(actor.user_id))
    await db.commit()
    return serialize_compensation(record)


@router.get("/loans")
async def list_loans(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.read")
    loans = (await db.scalars(select(EmployeeLoan).where(EmployeeLoan.tenant_id == actor.tenant_id).order_by(
        EmployeeLoan.created_at.desc()))).all()
    result = []
    for loan in loans:
        installments = (await db.scalars(select(EmployeeLoanInstallment).where(
            EmployeeLoanInstallment.loan_id == loan.id).order_by(EmployeeLoanInstallment.installment_number))).all()
        result.append(serialize_loan(loan, installments))
    return result


@router.post("/loans")
async def add_loan(data: EmployeeLoanCreate, actor: CurrentActor = Depends(current_actor),
                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.manage")
    try:
        loan = await create_employee_loan(db, actor.tenant_id, data.model_dump(mode="json"))
    except ValueError as error:
        raise _error(error) from error
    await audit(db, actor.tenant_id, "payroll.loan_created", "employee_loan", str(loan.id),
                {"employee_id": str(loan.employee_id), "loan_number": loan.loan_number,
                 "principal": str(loan.principal)}, str(actor.user_id))
    await db.commit()
    return serialize_loan(loan)


@router.post("/loans/{loan_id}/issue")
async def issue_loan(loan_id: uuid.UUID, data: EmployeeLoanIssue,
                     actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.approve")
    try:
        loan = await issue_employee_loan(db, actor.tenant_id, loan_id, data.model_dump(mode="json"), actor.user_id)
    except ValueError as error:
        raise _error(error) from error
    await audit(db, actor.tenant_id, "payroll.loan_issued", "employee_loan", str(loan.id),
                {"loan_number": loan.loan_number, "issued_on": loan.issued_on.isoformat(),
                 "journal_entry_id": str(loan.issued_journal_entry_id)}, str(actor.user_id))
    await db.commit()
    return serialize_loan(loan)


@router.get("/runs")
async def list_runs(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.read")
    runs = (await db.scalars(select(PayrollRun).where(PayrollRun.tenant_id == actor.tenant_id).order_by(
        PayrollRun.period_end.desc()))).all()
    result = []
    for run in runs:
        lines = (await db.scalars(select(PayrollRunLine).where(PayrollRunLine.payroll_run_id == run.id))).all()
        remittances = (await db.scalars(select(PayrollRemittance).where(
            PayrollRemittance.payroll_run_id == run.id).order_by(PayrollRemittance.due_on))).all()
        result.append(serialize_run(run, lines, remittances))
    return result


@router.post("/runs")
async def add_run(data: PayrollRunCreate, actor: CurrentActor = Depends(current_actor),
                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.run")
    try:
        run = await create_payroll_run(db, actor.tenant_id, data.model_dump(mode="json"), actor.user_id)
    except ValueError as error:
        raise _error(error) from error
    await audit(db, actor.tenant_id, "payroll.run_created", "payroll_run", str(run.id),
                {"run_number": run.run_number, "gross_pay": str(run.gross_pay), "net_pay": str(run.net_pay)},
                str(actor.user_id))
    await db.commit()
    return serialize_run(run)


@router.post("/runs/{run_id}/approve")
async def approve_run(run_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                      db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.approve")
    try:
        run = await approve_payroll_run(db, actor.tenant_id, run_id, actor.user_id)
    except ValueError as error:
        raise _error(error) from error
    await audit(db, actor.tenant_id, "payroll.run_approved", "payroll_run", str(run.id),
                {"run_number": run.run_number}, str(actor.user_id))
    await db.commit()
    return serialize_run(run)


@router.post("/runs/{run_id}/post")
async def post_run(run_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.post")
    try:
        run = await post_payroll_run(db, actor.tenant_id, run_id, actor.user_id)
    except ValueError as error:
        raise _error(error) from error
    await audit(db, actor.tenant_id, "payroll.run_posted", "payroll_run", str(run.id),
                {"run_number": run.run_number, "journal_entry_id": str(run.journal_entry_id)}, str(actor.user_id))
    await db.commit()
    return serialize_run(run)


@router.post("/runs/{run_id}/pay")
async def pay_run(run_id: uuid.UUID, data: PayrollPaymentCreate,
                  actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.pay")
    try:
        run = await pay_payroll_run(db, actor.tenant_id, run_id, data.model_dump(mode="json"), actor.user_id)
    except ValueError as error:
        raise _error(error) from error
    await audit(db, actor.tenant_id, "payroll.run_paid", "payroll_run", str(run.id),
                {"run_number": run.run_number, "journal_entry_id": str(run.payment_journal_entry_id)}, str(actor.user_id))
    await db.commit()
    return serialize_run(run)


@router.post("/runs/{run_id}/reverse")
async def reverse_run(run_id: uuid.UUID, data: JournalReversalCreate,
                      actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.post")
    try:
        run = await reverse_payroll_run(db, actor.tenant_id, run_id, data.reason, actor.user_id)
    except ValueError as error:
        raise _error(error) from error
    await db.commit()
    return serialize_run(run)


@router.post("/remittances/{remittance_id}/pay")
async def pay_remittance(remittance_id: uuid.UUID, data: PayrollRemittancePaymentCreate,
                         actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "payroll.remit")
    try:
        record = await pay_payroll_remittance(
            db, actor.tenant_id, remittance_id, data.model_dump(mode="json"), actor.user_id)
    except ValueError as error:
        raise _error(error) from error
    await audit(db, actor.tenant_id, "payroll.remittance_paid", "payroll_remittance", str(record.id),
                {"type": record.remittance_type, "amount": str(record.amount),
                 "reference": record.payment_reference}, str(actor.user_id))
    await db.commit()
    return {"id": str(record.id), "status": record.status, "paid_on": record.paid_on.isoformat(),
            "journal_entry_id": str(record.journal_entry_id)}
