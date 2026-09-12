"""Final accounting remediation regressions: M4, M5, M6, M10, L1, L4.

Wallet liability split, payroll reversal and remittance ordering, clinical and
pharmacy invoice voids, bank-statement continuity with reversal awareness,
tenant-timezone default dates, and manual journal reference uniqueness.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.models.accounting import (
    Account,
    BankStatement,
    BankStatementLine,
    FiscalPeriod,
    JournalEntry,
    JournalLine,
)
from app.models.base import Base
from app.models.clinical import Patient
from app.models.organization import Tenant, TenantSettings
from app.models.payroll import PayrollRemittance
from app.services.accounting import (
    approve_journal,
    post_journal,
    reverse_journal,
)
from app.services.bank_reconciliation import (
    confirm_match,
    validate_statement_continuity,
)
from app.services.clinical import create_pharmacy_invoice, void_pharmacy_invoice
from app.services.common import tenant_today
from app.services.hospital import create_clinical_invoice, void_clinical_invoice
from app.services.payroll import (
    approve_payroll_run,
    create_payroll_run,
    create_policy,
    pay_payroll_remittance,
    pay_payroll_run,
    post_payroll_run,
    reverse_payroll_run,
    upsert_compensation,
)


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        tenant = Tenant(name="Workflow Tenant", slug=f"wf-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, timezone="Africa/Lagos"))
        db.add(FiscalPeriod(tenant_id=tenant.id, name="2026",
                            starts_on=date(2026, 1, 1), ends_on=date(2026, 12, 31)))
        for code, kind in [("1000", "asset"), ("4000", "income")]:
            db.add(Account(tenant_id=tenant.id, code=code, name=code, account_type=kind))
        patient = Patient(tenant_id=tenant.id, patient_number=f"P-{uuid.uuid4().hex[:6]}",
                          full_name="Workflow Patient")
        db.add(patient)
        await db.flush()
        yield db, tenant, patient
        db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_wallet_liability_posts_to_the_split_2310_account(workspace):
    db, tenant, patient = workspace
    from app.services.hospital import credit_patient_wallet, refund_patient_wallet

    await credit_patient_wallet(db, tenant.id, patient_id=patient.id, amount=Decimal("500.00"),
                                description="Top up", user_id=uuid.uuid4(), device_id="test-device")
    wallet = await refund_patient_wallet(db, tenant.id, patient_id=patient.id,
                                         amount=Decimal("100.00"), reason="Cash back",
                                         user_id=uuid.uuid4(), device_id="test-device")
    await db.commit()
    assert wallet.balance == Decimal("400.00")
    salary_account = await db.scalar(select(Account).where(
        Account.tenant_id == tenant.id, Account.code == "2300"))
    wallet_account = await db.scalar(select(Account).where(
        Account.tenant_id == tenant.id, Account.code == "2310"))
    assert wallet_account is not None and wallet_account.allow_manual_posting is False
    entries = (await db.scalars(select(JournalLine).join(
        JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).where(
        JournalEntry.reference_type.in_(["patient_wallet_credit", "patient_wallet_refund"]),
        JournalEntry.tenant_id == tenant.id))).all()
    assert entries
    cash_account = await db.scalar(select(Account).where(
        Account.tenant_id == tenant.id, Account.code == "1000"))
    liability_sides = [line for line in entries if line.account_id != cash_account.id]
    assert liability_sides
    if salary_account:
        assert all(line.account_id != salary_account.id for line in entries)
    assert all(line.account_id == wallet_account.id for line in liability_sides)


def _payroll_payloads():
    # One PAYE bracket so a remittance is actually generated; everything
    # else flat so the run math stays trivial (gross 100, PAYE 7, net 93).
    policy = {"name": "Flat policy", "effective_from": "2026-01-01",
              "paye_brackets": [{"up_to": 300000, "rate": 0.07}],
              "pension_employee_rate": "0", "pension_employer_rate": "0",
              "nhf_rate": "0", "nsitf_employer_rate": "0"}
    return policy


@pytest.mark.asyncio
async def test_payroll_reversal_and_remittance_ordering(workspace):
    db, tenant, _patient = workspace
    maker, approver, poster = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await create_policy(db, tenant.id, _payroll_payloads())
    employee_id = uuid.uuid4()
    from app.models.organization import Employee
    db.add(Employee(tenant_id=tenant.id, id=employee_id, employee_number="EMP-1",
                    name="Payroll Staff", email="staff@example.test",
                    employment_status="active"))
    await db.flush()
    await upsert_compensation(db, tenant.id, {
        "employee_id": str(employee_id), "basic_salary": "100.00",
        "effective_from": "2026-01-01", "pension_enrolled": False,
        "nhf_enrolled": False, "nsitf_applicable": False,
    })

    async def build_run(period_start, period_end):
        run = await create_payroll_run(db, tenant.id, {
            "period_start": period_start, "period_end": period_end,
            "payment_date": period_end,
        }, maker)
        await approve_payroll_run(db, tenant.id, run.id, approver)
        return await post_payroll_run(db, tenant.id, run.id, poster)

    run = await build_run("2026-03-01", "2026-03-31")
    assert run.status == "posted" and Decimal(run.net_pay) == Decimal("93.00")
    remittance = (await db.scalars(select(PayrollRemittance).where(
        PayrollRemittance.payroll_run_id == run.id))).one()

    # Statutory money cannot leave before the employees were disbursed (M5).
    with pytest.raises(ValueError, match="disburse the payroll run"):
        await pay_payroll_remittance(db, tenant.id, remittance.id,
                                     {"paid_on": "2026-04-10",
                                      "payment_account_id": str(uuid.uuid4()),
                                      "reference": "PAYE-1"}, uuid.uuid4())

    reversed_run = await reverse_payroll_run(db, tenant.id, run.id,
                                             "Wrong policy applied", poster)
    await db.commit()
    assert reversed_run.status == "reversed"
    original = await db.get(JournalEntry, run.journal_entry_id)
    reversal = await db.get(JournalEntry, original.reversed_by_id)
    assert reversal.reference_type == "payroll_run_reversal"
    lines = (await db.scalars(select(JournalLine).where(
        JournalLine.journal_entry_id == reversal.id))).all()
    assert sum((line.debit for line in lines), Decimal(0)) == \
        sum((line.credit for line in lines), Decimal(0)) == Decimal("100.00")
    remittance = await db.get(PayrollRemittance, remittance.id)
    assert remittance.status == "cancelled"

    # A paid run cannot be reversed through this path.
    paid_run = await build_run("2026-04-01", "2026-04-30")
    cash = await db.scalar(select(Account).where(
        Account.tenant_id == tenant.id, Account.code == "1000"))
    await pay_payroll_run(db, tenant.id, paid_run.id, {
        "paid_on": "2026-04-30", "payment_account_id": str(cash.id),
        "reference": "SAL-1"}, poster)
    with pytest.raises(ValueError, match="posted, unpaid"):
        await reverse_payroll_run(db, tenant.id, paid_run.id, "Too late", poster)


@pytest.mark.asyncio
async def test_unpaid_clinical_and_pharmacy_invoices_can_be_voided(workspace):
    db, tenant, patient = workspace
    invoice = await create_clinical_invoice(db, tenant.id, {
        "patient_id": str(patient.id), "description": "Ward procedure",
        "amount": "250.00",
    }, "test-device")
    invoice = await void_clinical_invoice(db, tenant.id, invoice.id,
                                          "Billed in error", "test-device")
    await db.commit()
    assert invoice.status == "voided"
    original = await db.scalar(select(JournalEntry).where(
        JournalEntry.tenant_id == tenant.id, JournalEntry.reference_type == "clinical_invoice",
        JournalEntry.reference_id == invoice.id))
    reversal = await db.get(JournalEntry, original.reversed_by_id)
    assert reversal.reference_type == "clinical_invoice_void"
    lines = (await db.scalars(select(JournalLine).where(
        JournalLine.journal_entry_id == reversal.id))).all()
    assert sum((line.debit for line in lines), Decimal(0)) == Decimal("250.00")
    from app.models.accounting import Receivable
    ledger = await db.scalar(select(Receivable).where(
        Receivable.tenant_id == tenant.id, Receivable.source_id == invoice.id,
        Receivable.source_type == "clinical_invoice"))
    assert ledger.status == "voided"
    with pytest.raises(ValueError, match="not found|already been voided"):
        await void_clinical_invoice(db, tenant.id, invoice.id, "Again", "test-device")

    pharmacy_invoice = await create_pharmacy_invoice(db, tenant.id, {
        "patient_id": str(patient.id), "description": "Dispensed items",
        "amount": "80.00",
    }, "test-device")
    pharmacy_invoice = await void_pharmacy_invoice(db, tenant.id, pharmacy_invoice.id,
                                                   "Wrong items billed", "test-device")
    await db.commit()
    assert pharmacy_invoice.status == "voided"
    pharmacy_original = await db.scalar(select(JournalEntry).where(
        JournalEntry.tenant_id == tenant.id, JournalEntry.reference_type == "pharmacy_invoice",
        JournalEntry.reference_id == pharmacy_invoice.id))
    assert pharmacy_original.reversed_by_id


@pytest.mark.asyncio
async def test_bank_statement_continuity_and_reversed_journal_exclusion(workspace):
    db, tenant, _patient = workspace
    maker, approver = uuid.uuid4(), uuid.uuid4()
    journal = await post_journal(db, tenant.id, {
        "description": "Card settlement received",
        "entry_date": date(2026, 2, 2),
        "lines": [
            {"account_id": (await _cash(db, tenant.id)).id, "debit": "50.00"},
            {"account_id": (await _revenue(db, tenant.id)).id, "credit": "50.00"},
        ],
    }, maker)
    await approve_journal(db, tenant.id, journal.id, approver)
    await db.commit()

    # Continuity: the first statement for an account is accepted as-is...
    await validate_statement_continuity(db, tenant.id, (await _cash(db, tenant.id)).id,
                                        date(2026, 2, 28), Decimal("0.00"))
    statement = BankStatement(tenant_id=tenant.id, account_id=(await _cash(db, tenant.id)).id,
                              statement_date=date(2026, 2, 28),
                              opening_balance=Decimal("0.00"), closing_balance=Decimal("50.00"))
    db.add(statement)
    await db.flush()
    line = BankStatementLine(statement_id=statement.id, transaction_date=date(2026, 2, 2),
                             reference="SETTLE-1", description="Settlement", amount=Decimal("50.00"))
    db.add(line)
    await db.flush()
    await confirm_match(db, tenant.id, statement.id, line.id, journal.id, uuid.uuid4())
    await db.commit()
    # ...but a follow-on statement must start where the previous one ended.
    with pytest.raises(ValueError, match="continue from the previous statement"):
        await validate_statement_continuity(db, tenant.id, (await _cash(db, tenant.id)).id,
                                            date(2026, 3, 31), Decimal("10.00"))

    # A reversed journal is no longer matchable (M10).
    await reverse_journal(db, tenant.id, journal.id, "Posted in error", poster := uuid.uuid4())
    await db.commit()
    statement_two = BankStatement(tenant_id=tenant.id, account_id=(await _cash(db, tenant.id)).id,
                                  statement_date=date(2026, 3, 31),
                                  opening_balance=Decimal("50.00"), closing_balance=Decimal("90.00"))
    db.add(statement_two)
    await db.flush()
    line_two = BankStatementLine(statement_id=statement_two.id, transaction_date=date(2026, 3, 5),
                                 reference="SETTLE-2", description="New settlement",
                                 amount=Decimal("40.00"))
    db.add(line_two)
    await db.flush()
    from app.services.bank_reconciliation import auto_match
    result = await auto_match(db, tenant.id, statement_two.id, uuid.uuid4())
    assert result["matched"] == 0 and result["unmatched"] == 1


@pytest.mark.asyncio
async def test_default_dates_use_the_tenant_timezone(workspace):
    db, tenant, _patient = workspace
    expected = datetime.now(ZoneInfo("Africa/Lagos")).date()
    assert await tenant_today(db, tenant.id) == expected


@pytest.mark.asyncio
async def test_manual_journals_cannot_reuse_a_reference(workspace):
    db, tenant, _patient = workspace
    payload = {
        "description": "Adjustment",
        "entry_date": date(2026, 2, 2),
        "reference_id": str(uuid.uuid4()),
        "lines": [
            {"account_id": (await _cash(db, tenant.id)).id, "debit": "10.00"},
            {"account_id": (await _revenue(db, tenant.id)).id, "credit": "10.00"},
        ],
    }
    await post_journal(db, tenant.id, payload, uuid.uuid4())
    with pytest.raises(IntegrityError):
        await post_journal(db, tenant.id, payload, uuid.uuid4())
        await db.flush()


async def _cash(db, tenant_id):
    return await db.scalar(select(Account).where(
        Account.tenant_id == tenant_id, Account.code == "1000"))


async def _revenue(db, tenant_id):
    return await db.scalar(select(Account).where(
        Account.tenant_id == tenant_id, Account.code == "4000"))
