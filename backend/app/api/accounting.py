import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, current_actor
from app.db.session import get_db
from app.models.accounting import (
    Account,
    BankStatement,
    BankStatementLine,
    Budget,
    BudgetLine,
    FiscalPeriod,
    JournalEntry,
    JournalLine,
    Payable,
    Receivable,
)
from app.models.purchasing import Supplier
from app.models.store import Customer
from app.schemas.accounting import (
    AccountCreate,
    BankStatementCreate,
    BankStatementLineCreate,
    BudgetCreate,
    FiscalPeriodClose,
    FiscalPeriodCreate,
    JournalCreate,
    JournalReversalCreate,
    LedgerDocumentCreate,
    LedgerSettlementCreate,
)
from app.services.accounting import (
    PROTECTED_CODES,
    approve_journal,
    close_fiscal_period,
    create_account,
    create_fiscal_period,
    create_payable,
    create_receivable,
    financial_statements,
    post_journal,
    reverse_journal,
    settle_payable,
    settle_receivable,
    trial_balance,
)
from app.services.accounting_reports import CREDIT_NORMAL, SETTLEMENT_CODES, effective_date
from app.services.accounting_reports import general_ledger as ledger_report
from app.services.audit import audit
from app.services.bank_reconciliation import (
    auto_match,
    confirm_match,
    locked_statement,
    reconcile_statement,
    validate_statement_continuity,
)

router = APIRouter(prefix="/accounting", tags=["accounting"])


@router.get("/controls")
async def accounting_controls(
    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)
):
    await authorize(db, actor, "accounting.read")
    from app.services.accounting_reports import ledger_controls

    return await ledger_controls(db, actor.tenant_id)


@router.get("/contacts")
async def accounting_contacts(
    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)
):
    await authorize(db, actor, "accounting.read")
    result = {}
    for model, key in ((Supplier, "suppliers"), (Customer, "customers")):
        rows = (
            await db.scalars(
                select(model)
                .where(model.tenant_id == actor.tenant_id, model.active.is_(True))
                .order_by(model.name)
            )
        ).all()
        result[key] = [{"id": str(row.id), "name": row.name} for row in rows]
    return result


@router.post("/budgets")
async def create_budget(
    data: BudgetCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.manage")
    if data.ends_on < data.starts_on:
        raise HTTPException(400, "budget end date must not precede start date")
    if any(line.department for line in data.lines):
        raise HTTPException(
            400, "department budgets require journal dimensions; use account-level budgets"
        )
    if len({line.account_id for line in data.lines}) != len(data.lines):
        raise HTTPException(400, "each account may appear only once in a budget")
    account_ids = {line.account_id for line in data.lines}
    accounts = (
        await db.scalars(
            select(Account).where(Account.tenant_id == actor.tenant_id, Account.id.in_(account_ids))
        )
    ).all()
    if len(accounts) != len(account_ids):
        raise HTTPException(400, "budget contains an account outside this tenant")
    budget = Budget(
        tenant_id=actor.tenant_id, name=data.name, starts_on=data.starts_on, ends_on=data.ends_on
    )
    db.add(budget)
    await db.flush()
    db.add_all([BudgetLine(budget_id=budget.id, **line.model_dump()) for line in data.lines])
    await audit(
        db,
        actor.tenant_id,
        "budget.created",
        "budget",
        str(budget.id),
        {"name": budget.name},
        str(actor.user_id),
    )
    await db.commit()
    return {"id": str(budget.id), "status": budget.status}


@router.post("/budgets/{budget_id}/approve")
async def approve_budget(
    budget_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    # Approval is deliberately a different capability from creation, mirroring
    # the journal maker-checker: accounting.manage drafts, accounting.approve
    # commits the budget.
    await authorize(db, actor, "accounting.approve")
    budget = await db.scalar(
        select(Budget)
        .where(Budget.id == budget_id, Budget.tenant_id == actor.tenant_id)
        .with_for_update()
    )
    if not budget or budget.status != "draft":
        raise HTTPException(409, "draft budget not found")
    if not await db.scalar(select(BudgetLine.id).where(BudgetLine.budget_id == budget.id).limit(1)):
        raise HTTPException(409, "budget has no allocations to approve")
    budget.status, budget.approved_by_user_id = "approved", actor.user_id
    await audit(
        db, actor.tenant_id, "budget.approved", "budget", str(budget.id), {}, str(actor.user_id)
    )
    await db.commit()
    return {"id": str(budget.id), "status": budget.status}


@router.get("/budgets")
async def list_budgets(
    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)
):
    await authorize(db, actor, "accounting.read")
    records = (
        await db.scalars(
            select(Budget)
            .where(Budget.tenant_id == actor.tenant_id)
            .order_by(Budget.starts_on.desc())
        )
    ).all()
    allocation_rows = (
        await db.scalars(
            select(BudgetLine)
            .join(Budget, Budget.id == BudgetLine.budget_id)
            .where(Budget.tenant_id == actor.tenant_id)
        )
    ).all()
    allocations = {}
    for line in allocation_rows:
        allocations.setdefault(line.budget_id, []).append(
            {
                "account_id": str(line.account_id),
                "department": line.department,
                "amount": str(line.amount),
            }
        )
    return [
        {
            "id": str(item.id),
            "name": item.name,
            "starts_on": item.starts_on.isoformat(),
            "ends_on": item.ends_on.isoformat(),
            "status": item.status,
            "lines": allocations.get(item.id, []),
        }
        for item in records
    ]


@router.get("/budgets/{budget_id}/variance")
async def budget_variance(
    budget_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "reports.read")
    budget = await db.scalar(
        select(Budget).where(Budget.id == budget_id, Budget.tenant_id == actor.tenant_id)
    )
    if not budget:
        raise HTTPException(404, "budget not found")
    lines = (await db.scalars(select(BudgetLine).where(BudgetLine.budget_id == budget.id))).all()
    result = []
    for line in lines:
        account_record = await db.scalar(
            select(Account).where(
                Account.id == line.account_id, Account.tenant_id == actor.tenant_id
            )
        )
        if not account_record:
            raise HTTPException(409, "budget account requires review")
        actual = await db.scalar(
            select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0))
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(
                JournalLine.account_id == line.account_id,
                JournalEntry.tenant_id == actor.tenant_id,
                JournalEntry.posted.is_(True),
                JournalEntry.approval_status == "approved",
                effective_date() >= budget.starts_on,
                effective_date() <= budget.ends_on,
            )
        )
        actual = (actual or 0) * (-1 if account_record.account_type in CREDIT_NORMAL else 1)
        result.append(
            {
                "account_id": str(line.account_id),
                "department": line.department,
                "budget": str(line.amount),
                "actual": None if line.department else str(actual),
                "variance": None if line.department else str(line.amount - actual),
                "note": "Department actuals unavailable: journals have no department dimension."
                if line.department
                else None,
            }
        )
    return {
        "budget_id": str(budget.id),
        "name": budget.name,
        "status": budget.status,
        "lines": result,
    }


@router.post("/bank-statements")
async def add_bank_statement(
    data: BankStatementCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.manage")
    account_record = await db.scalar(
        select(Account).where(
            Account.id == data.account_id,
            Account.tenant_id == actor.tenant_id,
            Account.account_type == "asset",
            Account.active.is_(True),
            Account.code.in_(SETTLEMENT_CODES),
        )
    )
    if not account_record:
        raise HTTPException(400, "select an active system cash or settlement account")
    try:
        await validate_statement_continuity(
            db, actor.tenant_id, data.account_id, data.statement_date, data.opening_balance
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    statement = BankStatement(tenant_id=actor.tenant_id, **data.model_dump())
    db.add(statement)
    await db.flush()
    await audit(
        db,
        actor.tenant_id,
        "bank_statement.created",
        "bank_statement",
        str(statement.id),
        {"account_id": str(statement.account_id), "statement_date": str(statement.statement_date)},
        str(actor.user_id),
    )
    await db.commit()
    return {"id": str(statement.id), "status": statement.status}


@router.get("/bank-statements")
async def list_bank_statements(
    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)
):
    await authorize(db, actor, "accounting.read")
    statements = (
        await db.scalars(
            select(BankStatement)
            .where(BankStatement.tenant_id == actor.tenant_id)
            .order_by(BankStatement.statement_date.desc())
        )
    ).all()
    return [
        {
            "id": str(item.id),
            "account_id": str(item.account_id),
            "statement_date": item.statement_date.isoformat(),
            "opening_balance": str(item.opening_balance),
            "closing_balance": str(item.closing_balance),
            "status": item.status,
        }
        for item in statements
    ]


@router.get("/bank-statements/{statement_id}/lines")
async def list_bank_statement_lines(
    statement_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.read")
    statement = await db.scalar(
        select(BankStatement).where(
            BankStatement.id == statement_id, BankStatement.tenant_id == actor.tenant_id
        )
    )
    if not statement:
        raise HTTPException(404, "bank statement not found")
    lines = (
        await db.scalars(
            select(BankStatementLine)
            .where(BankStatementLine.statement_id == statement.id)
            .order_by(BankStatementLine.transaction_date)
        )
    ).all()
    return [
        {
            "id": str(item.id),
            "transaction_date": item.transaction_date.isoformat(),
            "reference": item.reference,
            "description": item.description,
            "amount": str(item.amount),
            "matched_journal_id": str(item.matched_journal_id) if item.matched_journal_id else None,
        }
        for item in lines
    ]


@router.post("/bank-statements/{statement_id}/lines")
async def add_bank_statement_line(
    statement_id: uuid.UUID,
    data: BankStatementLineCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.manage")
    try:
        statement = await locked_statement(db, actor.tenant_id, statement_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if data.transaction_date > statement.statement_date or data.amount == 0:
        raise HTTPException(
            400,
            "a nonzero amount and a transaction date on or before the statement date are required",
        )
    line = BankStatementLine(statement_id=statement.id, **data.model_dump())
    db.add(line)
    await db.flush()
    await audit(
        db,
        actor.tenant_id,
        "bank_statement.line_added",
        "bank_statement",
        str(statement.id),
        {"line_id": str(line.id), "amount": str(line.amount)},
        str(actor.user_id),
    )
    await db.commit()
    return {"id": str(line.id), "matched": False}


@router.post("/bank-statements/{statement_id}/auto-match")
async def auto_match_bank_statement(
    statement_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.manage")
    try:
        result = await auto_match(db, actor.tenant_id, statement_id, actor.user_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "bank_statement.auto_matched",
        "bank_statement",
        str(statement_id),
        result,
        str(actor.user_id),
    )
    await db.commit()
    return result


@router.post("/bank-statements/{statement_id}/lines/{line_id}/confirm")
async def confirm_bank_match(
    statement_id: uuid.UUID,
    line_id: uuid.UUID,
    journal_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.manage")
    try:
        line = await confirm_match(
            db, actor.tenant_id, statement_id, line_id, journal_id, actor.user_id
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "bank_statement.line_matched",
        "bank_statement",
        str(statement_id),
        {"line_id": str(line.id), "journal_id": str(journal_id)},
        str(actor.user_id),
    )
    await db.commit()
    return {"id": str(line.id), "matched_journal_id": str(journal_id), "matched": True}


@router.post("/bank-statements/{statement_id}/reconcile")
async def finish_reconciliation(
    statement_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.manage")
    try:
        statement = await reconcile_statement(db, actor.tenant_id, statement_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "bank_statement.reconciled",
        "bank_statement",
        str(statement.id),
        {"closing_balance": str(statement.closing_balance)},
        str(actor.user_id),
    )
    await db.commit()
    return {"id": str(statement.id), "status": statement.status}


@router.get("/accounts")
async def list_accounts(
    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)
):
    await authorize(db, actor, "accounting.read")
    accounts = (
        await db.scalars(
            select(Account).where(Account.tenant_id == actor.tenant_id).order_by(Account.code)
        )
    ).all()
    return [
        {
            "id": str(item.id),
            "code": item.code,
            "name": item.name,
            "account_type": item.account_type,
            "active": item.active,
            "is_system": item.is_system,
            "allow_manual_posting": item.allow_manual_posting
            and item.code not in PROTECTED_CODES,
            "settlement_allowed": item.active
            and item.account_type == "asset"
            and item.code in SETTLEMENT_CODES,
        }
        for item in accounts
    ]


@router.post("/accounts")
async def add_account(
    data: AccountCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.manage")
    try:
        record = await create_account(db, actor.tenant_id, data.model_dump())
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "account.created",
        "account",
        str(record.id),
        {"code": record.code, "name": record.name},
        str(actor.user_id),
    )
    await db.commit()
    return {
        "id": str(record.id),
        "code": record.code,
        "name": record.name,
        "account_type": record.account_type,
    }


async def _set_account_active(
    account_id: uuid.UUID,
    active: bool,
    actor: CurrentActor,
    db: AsyncSession,
) -> dict:
    account_record = await db.scalar(
        select(Account)
        .where(Account.id == account_id, Account.tenant_id == actor.tenant_id)
        .with_for_update()
    )
    if not account_record:
        raise HTTPException(404, "account not found")
    if account_record.is_system or account_record.code in PROTECTED_CODES:
        # System/control accounts stay in the workspace in both directions:
        # every operational posting path relies on their existence and type.
        raise HTTPException(
            400, "system and control accounts cannot be activated or deactivated manually"
        )
    if account_record.active == active:
        raise HTTPException(
            409, "account is already active" if active else "account is already inactive"
        )
    account_record.active = active
    await audit(
        db,
        actor.tenant_id,
        "account.activated" if active else "account.deactivated",
        "account",
        str(account_record.id),
        {"code": account_record.code, "name": account_record.name},
        str(actor.user_id),
    )
    await db.commit()
    return {
        "id": str(account_record.id),
        "code": account_record.code,
        "name": account_record.name,
        "active": account_record.active,
    }


@router.post("/accounts/{account_id}/deactivate")
async def deactivate_account(
    account_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.manage")
    return await _set_account_active(account_id, False, actor, db)


@router.post("/accounts/{account_id}/activate")
async def activate_account(
    account_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.manage")
    return await _set_account_active(account_id, True, actor, db)


@router.post("/journals")
async def add_journal(
    data: JournalCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.post")
    try:
        entry = await post_journal(db, actor.tenant_id, data.model_dump(mode="json"), actor.user_id)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "journal.submitted",
        "journal_entry",
        str(entry.id),
        {"description": entry.description},
        str(actor.user_id),
    )
    await db.commit()
    return {
        "id": str(entry.id),
        "description": entry.description,
        "posted": entry.posted,
        "approval_status": entry.approval_status,
    }


@router.post("/periods")
async def add_period(
    data: FiscalPeriodCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.period.manage")
    try:
        period = await create_fiscal_period(db, actor.tenant_id, data.model_dump())
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "fiscal_period.created",
        "fiscal_period",
        str(period.id),
        {"name": period.name, "starts_on": str(period.starts_on), "ends_on": str(period.ends_on)},
        str(actor.user_id),
    )
    await db.commit()
    return {
        "id": str(period.id),
        "name": period.name,
        "starts_on": period.starts_on.isoformat(),
        "ends_on": period.ends_on.isoformat(),
        "status": period.status,
    }


@router.get("/periods")
async def list_periods(
    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)
):
    await authorize(db, actor, "accounting.read")
    periods = (
        await db.scalars(
            select(FiscalPeriod)
            .where(FiscalPeriod.tenant_id == actor.tenant_id)
            .order_by(FiscalPeriod.starts_on.desc())
        )
    ).all()
    return [
        {
            "id": str(item.id),
            "name": item.name,
            "starts_on": item.starts_on.isoformat(),
            "ends_on": item.ends_on.isoformat(),
            "status": item.status,
            "closed_at": item.closed_at.isoformat() if item.closed_at else None,
        }
        for item in periods
    ]


@router.post("/periods/{period_id}/close")
async def close_period(
    period_id: uuid.UUID,
    data: FiscalPeriodClose,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.period.manage")
    try:
        period = await close_fiscal_period(db, actor.tenant_id, period_id, actor.user_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "fiscal_period.closed",
        "fiscal_period",
        str(period.id),
        {"name": period.name, "closed_at": period.closed_at.isoformat()},
        str(actor.user_id),
        reason=data.closing_note,
    )
    await db.commit()
    return {
        "id": str(period.id),
        "status": period.status,
        "closed_at": period.closed_at.isoformat(),
    }


@router.post("/journals/{journal_id}/approve")
async def approve(
    journal_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.approve")
    try:
        entry = await approve_journal(db, actor.tenant_id, journal_id, actor.user_id)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "journal.approved",
        "journal_entry",
        str(entry.id),
        {"approved_by": str(actor.user_id)},
        str(actor.user_id),
    )
    await db.commit()
    return {"id": str(entry.id), "status": entry.approval_status, "posted": entry.posted}


@router.post("/journals/{journal_id}/reverse")
async def reverse(
    journal_id: uuid.UUID,
    data: JournalReversalCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.post")
    await authorize(db, actor, "accounting.approve")
    try:
        entry = await reverse_journal(
            db, actor.tenant_id, journal_id, data.reason, actor.user_id, data.entry_date
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "journal.reversed",
        "journal_entry",
        str(journal_id),
        {"reversal_journal_id": str(entry.id)},
        str(actor.user_id),
        reason=data.reason,
    )
    await db.commit()
    return {
        "id": str(entry.id),
        "reversal_of_id": str(entry.reversal_of_id),
        "posted": entry.posted,
    }


@router.post("/journals/{journal_id}/reject")
async def reject_journal(
    journal_id: uuid.UUID,
    data: JournalReversalCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.approve")
    entry = await db.scalar(
        select(JournalEntry)
        .where(JournalEntry.id == journal_id, JournalEntry.tenant_id == actor.tenant_id)
        .with_for_update()
    )
    if not entry or entry.posted or entry.approval_status != "pending":
        raise HTTPException(409, "only a pending unposted journal can be rejected")
    if entry.created_by_user_id == actor.user_id:
        raise HTTPException(409, "a journal requires independent review")
    entry.approval_status = "rejected"
    await audit(
        db,
        actor.tenant_id,
        "journal.rejected",
        "journal_entry",
        str(entry.id),
        {},
        str(actor.user_id),
        reason=data.reason,
    )
    await db.commit()
    return {"id": str(entry.id), "status": "rejected", "posted": False}


@router.post("/payables")
async def add_payable(
    data: LedgerDocumentCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.payables.manage")
    if not data.supplier_id:
        raise HTTPException(400, "supplier_id is required")
    try:
        record = await create_payable(db, actor.tenant_id, data.model_dump(), actor.user_id)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "payable.created",
        "payable",
        str(record.id),
        {
            "amount": str(record.amount),
            "source_journal_entry_id": str(record.source_journal_entry_id),
        },
        str(actor.user_id),
    )
    await db.commit()
    return {
        "id": str(record.id),
        "reference": record.reference,
        "amount": str(record.amount),
        "status": record.status,
    }


@router.get("/payables")
async def list_payables(
    limit: int | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.read")
    query = (
        select(Payable)
        .where(Payable.tenant_id == actor.tenant_id)
        .order_by(Payable.created_at.desc())
    )
    if limit is not None:
        query = query.limit(max(1, min(limit, 1000)))
    records = (await db.scalars(query)).all()
    return [
        {
            "id": str(item.id),
            "reference": item.reference,
            "amount": str(item.amount),
            "paid_amount": str(item.paid_amount),
            "status": item.status,
            "due_date": item.due_date.isoformat() if item.due_date else None,
            "source_type": item.source_type,
            "description": item.description,
            "source_journal_entry_id": str(item.source_journal_entry_id)
            if item.source_journal_entry_id
            else None,
            "can_settle": bool(
                item.source_journal_entry_id
                and item.source_type
                in {"manual_payable", "manual_receivable", "purchase_receive", "pos_credit_sale"}
            ),
        }
        for item in records
    ]


@router.post("/payables/{payable_id}/settlements")
async def settle_payable_document(
    payable_id: uuid.UUID,
    data: LedgerSettlementCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.payables.manage")
    try:
        record = await settle_payable(
            db, actor.tenant_id, payable_id, data.model_dump(mode="json"), actor.user_id
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "payable.settled",
        "payable",
        str(payable_id),
        {
            "amount": str(record.amount),
            "reference": record.reference,
            "journal_entry_id": str(record.journal_entry_id),
        },
        str(actor.user_id),
    )
    await db.commit()
    return {
        "id": str(record.id),
        "amount": str(record.amount),
        "journal_entry_id": str(record.journal_entry_id),
    }


@router.post("/receivables")
async def add_receivable(
    data: LedgerDocumentCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.receivables.manage")
    if not data.customer_id:
        raise HTTPException(400, "customer_id is required")
    try:
        record = await create_receivable(db, actor.tenant_id, data.model_dump(), actor.user_id)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "receivable.created",
        "receivable",
        str(record.id),
        {
            "amount": str(record.amount),
            "source_journal_entry_id": str(record.source_journal_entry_id),
        },
        str(actor.user_id),
    )
    await db.commit()
    return {
        "id": str(record.id),
        "reference": record.reference,
        "amount": str(record.amount),
        "status": record.status,
    }


@router.get("/receivables")
async def list_receivables(
    limit: int | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.read")
    query = (
        select(Receivable)
        .where(Receivable.tenant_id == actor.tenant_id)
        .order_by(Receivable.created_at.desc())
    )
    if limit is not None:
        query = query.limit(max(1, min(limit, 1000)))
    records = (await db.scalars(query)).all()
    return [
        {
            "id": str(item.id),
            "reference": item.reference,
            "amount": str(item.amount),
            "received_amount": str(item.received_amount),
            "status": item.status,
            "due_date": item.due_date.isoformat() if item.due_date else None,
            "source_type": item.source_type,
            "description": item.description,
            "source_journal_entry_id": str(item.source_journal_entry_id)
            if item.source_journal_entry_id
            else None,
            "can_settle": bool(
                item.source_journal_entry_id
                and item.source_type
                in {"manual_payable", "manual_receivable", "purchase_receive", "pos_credit_sale"}
            ),
        }
        for item in records
    ]


@router.post("/receivables/{receivable_id}/settlements")
async def settle_receivable_document(
    receivable_id: uuid.UUID,
    data: LedgerSettlementCreate,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.receivables.manage")
    try:
        record = await settle_receivable(
            db, actor.tenant_id, receivable_id, data.model_dump(mode="json"), actor.user_id
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(
        db,
        actor.tenant_id,
        "receivable.settled",
        "receivable",
        str(receivable_id),
        {
            "amount": str(record.amount),
            "reference": record.reference,
            "journal_entry_id": str(record.journal_entry_id),
        },
        str(actor.user_id),
    )
    await db.commit()
    return {
        "id": str(record.id),
        "amount": str(record.amount),
        "journal_entry_id": str(record.journal_entry_id),
    }


@router.get("/journals")
async def list_journals(
    limit: int | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.read")
    query = (
        select(JournalEntry)
        .where(JournalEntry.tenant_id == actor.tenant_id)
        .order_by(JournalEntry.created_at.desc())
    )
    if limit is not None:
        query = query.limit(max(1, min(limit, 1000)))
    entries = (await db.scalars(query)).all()
    return [
        {
            "id": str(item.id),
            "reference_type": item.reference_type,
            "reference_id": str(item.reference_id),
            "description": item.description,
            "entry_date": item.entry_date.isoformat() if item.entry_date else None,
            "created_by_user_id": str(item.created_by_user_id) if item.created_by_user_id else None,
            "reversal_of_id": str(item.reversal_of_id) if item.reversal_of_id else None,
            "approval_status": item.approval_status,
            "reversed_by_id": str(item.reversed_by_id) if item.reversed_by_id else None,
            "posted": item.posted,
            "created_at": item.created_at.isoformat(),
        }
        for item in entries
    ]


@router.get("/general-ledger")
async def general_ledger(
    account_id: uuid.UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.read")
    try:
        return await ledger_report(db, actor.tenant_id, account_id, from_date, to_date)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.get("/reports/trial-balance")
async def get_trial_balance(
    from_date: date | None = None,
    to_date: date | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "reports.read")
    try:
        return {"items": await trial_balance(db, actor.tenant_id, from_date, to_date)}
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.get("/reports/financial-statements")
async def get_financial_statements(
    from_date: date | None = None,
    to_date: date | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "reports.read")
    try:
        return await financial_statements(db, actor.tenant_id, from_date, to_date)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.get("/dashboard")
async def accounting_dashboard(
    actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)
):
    await authorize(db, actor, "accounting.read")
    # Aggregated in SQL: loading every document and journal into Python does
    # not survive a real ledger (L2 remediation).
    open_payables = await db.scalar(
        select(func.coalesce(func.sum(Payable.amount - Payable.paid_amount), 0)).where(
            Payable.tenant_id == actor.tenant_id,
            Payable.status.not_in({"paid", "voided", "cancelled"}),
        )
    )
    open_receivables = await db.scalar(
        select(func.coalesce(func.sum(Receivable.amount - Receivable.received_amount), 0)).where(
            Receivable.tenant_id == actor.tenant_id,
            Receivable.status.not_in({"paid", "voided", "cancelled"}),
        )
    )
    unposted_journals = await db.scalar(
        select(func.count(JournalEntry.id)).where(
            JournalEntry.tenant_id == actor.tenant_id, JournalEntry.posted.is_(False)
        )
    )
    pending_journals = await db.scalar(
        select(func.count(JournalEntry.id)).where(
            JournalEntry.tenant_id == actor.tenant_id, JournalEntry.approval_status == "pending"
        )
    )
    return {
        "open_payables": str(open_payables),
        "open_receivables": str(open_receivables),
        "unposted_journals": int(unposted_journals or 0),
        "pending_approval_journals": int(pending_journals or 0),
    }


@router.get("/journals/{journal_id}")
async def journal_detail(
    journal_id: uuid.UUID,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    await authorize(db, actor, "accounting.read")
    entry = await db.scalar(
        select(JournalEntry).where(
            JournalEntry.id == journal_id, JournalEntry.tenant_id == actor.tenant_id
        )
    )
    if not entry:
        raise HTTPException(404, "journal not found")
    rows = (
        await db.execute(
            select(JournalLine, Account)
            .join(Account, Account.id == JournalLine.account_id)
            .where(JournalLine.journal_entry_id == entry.id, Account.tenant_id == actor.tenant_id)
            .order_by(Account.code, JournalLine.id)
        )
    ).all()
    return {
        "id": str(entry.id),
        "description": entry.description,
        "entry_date": str(entry.entry_date or entry.created_at.date()),
        "posted": entry.posted,
        "approval_status": entry.approval_status,
        "created_by_user_id": str(entry.created_by_user_id) if entry.created_by_user_id else None,
        "lines": [
            {
                "id": str(line.id),
                "account_id": str(account.id),
                "account_code": account.code,
                "account_name": account.name,
                "debit": str(line.debit),
                "credit": str(line.credit),
            }
            for line, account in rows
        ],
    }
