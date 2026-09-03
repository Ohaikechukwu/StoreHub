import uuid

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, current_actor
from app.db.session import get_db
from app.models.accounting import (Account, BankStatement, BankStatementLine, Budget, BudgetLine, FiscalPeriod,
                                   JournalEntry, JournalLine, LedgerSettlement, Payable, Receivable)
from app.schemas.accounting import (AccountCreate, FiscalPeriodClose, FiscalPeriodCreate,
                                    JournalCreate, JournalReversalCreate, LedgerDocumentCreate,
                                    LedgerSettlementCreate, BankStatementCreate, BankStatementLineCreate,
                                    BudgetCreate)
from app.services.accounting import (approve_journal, close_fiscal_period, create_account, create_fiscal_period,
                                     create_payable, create_receivable, financial_statements,
                                     post_journal, reverse_journal, settle_payable, settle_receivable, trial_balance)
from app.services.audit import audit

router = APIRouter(prefix="/accounting", tags=["accounting"])


@router.post("/budgets")
async def create_budget(data: BudgetCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.manage")
    if data.ends_on < data.starts_on:
        raise HTTPException(400, "budget end date must not precede start date")
    account_ids = {line.account_id for line in data.lines}
    accounts = (await db.scalars(select(Account).where(Account.tenant_id == actor.tenant_id,
                                                       Account.id.in_(account_ids)))).all()
    if len(accounts) != len(account_ids):
        raise HTTPException(400, "budget contains an account outside this tenant")
    budget = Budget(tenant_id=actor.tenant_id, name=data.name, starts_on=data.starts_on, ends_on=data.ends_on)
    db.add(budget)
    await db.flush()
    db.add_all([BudgetLine(budget_id=budget.id, **line.model_dump()) for line in data.lines])
    await audit(db, actor.tenant_id, "budget.created", "budget", str(budget.id), {"name": budget.name}, str(actor.user_id))
    await db.commit()
    return {"id": str(budget.id), "status": budget.status}


@router.post("/budgets/{budget_id}/approve")
async def approve_budget(budget_id: uuid.UUID, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.manage")
    budget = await db.scalar(select(Budget).where(Budget.id == budget_id, Budget.tenant_id == actor.tenant_id))
    if not budget or budget.status != "draft":
        raise HTTPException(409, "draft budget not found")
    budget.status, budget.approved_by_user_id = "approved", actor.user_id
    await db.commit()
    return {"id": str(budget.id), "status": budget.status}


@router.get("/budgets")
async def list_budgets(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.read")
    records = (await db.scalars(select(Budget).where(Budget.tenant_id == actor.tenant_id).order_by(
        Budget.starts_on.desc()))).all()
    return [{"id": str(item.id), "name": item.name, "starts_on": item.starts_on.isoformat(),
             "ends_on": item.ends_on.isoformat(), "status": item.status} for item in records]


@router.get("/budgets/{budget_id}/variance")
async def budget_variance(budget_id: uuid.UUID, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    budget = await db.scalar(select(Budget).where(Budget.id == budget_id, Budget.tenant_id == actor.tenant_id))
    if not budget:
        raise HTTPException(404, "budget not found")
    lines = (await db.scalars(select(BudgetLine).where(BudgetLine.budget_id == budget.id))).all()
    result = []
    for line in lines:
        actual = await db.scalar(select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0)).join(
            JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).where(
            JournalLine.account_id == line.account_id, JournalEntry.tenant_id == actor.tenant_id,
            JournalEntry.posted.is_(True), JournalEntry.approval_status == "approved",
            JournalEntry.entry_date >= budget.starts_on, JournalEntry.entry_date <= budget.ends_on))
        result.append({"account_id": str(line.account_id), "department": line.department,
                       "budget": str(line.amount), "actual": str(actual or 0),
                       "variance": str(line.amount - (actual or 0))})
    return {"budget_id": str(budget.id), "name": budget.name, "status": budget.status, "lines": result}


@router.post("/bank-statements")
async def add_bank_statement(data: BankStatementCreate, actor: CurrentActor = Depends(current_actor),
                            db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.manage")
    account_record = await db.scalar(select(Account).where(Account.id == data.account_id,
                                                            Account.tenant_id == actor.tenant_id,
                                                            Account.account_type == "asset"))
    if not account_record:
        raise HTTPException(400, "bank statement account must be an asset account")
    statement = BankStatement(tenant_id=actor.tenant_id, **data.model_dump())
    db.add(statement)
    await db.flush()
    await db.commit()
    return {"id": str(statement.id), "status": statement.status}


@router.get("/bank-statements")
async def list_bank_statements(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.read")
    statements = (await db.scalars(select(BankStatement).where(
        BankStatement.tenant_id == actor.tenant_id).order_by(BankStatement.statement_date.desc()))).all()
    return [{"id": str(item.id), "account_id": str(item.account_id),
             "statement_date": item.statement_date.isoformat(), "opening_balance": str(item.opening_balance),
             "closing_balance": str(item.closing_balance), "status": item.status} for item in statements]


@router.get("/bank-statements/{statement_id}/lines")
async def list_bank_statement_lines(statement_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.read")
    statement = await db.scalar(select(BankStatement).where(
        BankStatement.id == statement_id, BankStatement.tenant_id == actor.tenant_id))
    if not statement:
        raise HTTPException(404, "bank statement not found")
    lines = (await db.scalars(select(BankStatementLine).where(
        BankStatementLine.statement_id == statement.id).order_by(BankStatementLine.transaction_date))).all()
    return [{"id": str(item.id), "transaction_date": item.transaction_date.isoformat(),
             "reference": item.reference, "description": item.description, "amount": str(item.amount),
             "matched_journal_id": str(item.matched_journal_id) if item.matched_journal_id else None}
            for item in lines]


@router.post("/bank-statements/{statement_id}/lines")
async def add_bank_statement_line(statement_id: uuid.UUID, data: BankStatementLineCreate,
                                  actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.manage")
    statement = await db.scalar(select(BankStatement).where(BankStatement.id == statement_id,
                                                              BankStatement.tenant_id == actor.tenant_id))
    if not statement or statement.status != "open":
        raise HTTPException(404, "open bank statement not found")
    line = BankStatementLine(statement_id=statement.id, **data.model_dump())
    db.add(line)
    await db.commit()
    return {"id": str(line.id), "matched": False}


@router.post("/bank-statements/{statement_id}/auto-match")
async def auto_match_bank_statement(statement_id: uuid.UUID,
                                    actor: CurrentActor = Depends(current_actor),
                                    db: AsyncSession = Depends(get_db)):
    """Match statement lines to unique posted journals on the statement account."""
    await authorize(db, actor, "accounting.manage")
    statement = await db.scalar(select(BankStatement).where(
        BankStatement.id == statement_id, BankStatement.tenant_id == actor.tenant_id))
    if not statement or statement.status != "open":
        raise HTTPException(404, "open bank statement not found")
    lines = (await db.scalars(select(BankStatementLine).where(
        BankStatementLine.statement_id == statement.id,
        BankStatementLine.matched_journal_id.is_(None)))).all()
    journals = (await db.scalars(select(JournalEntry).where(
        JournalEntry.tenant_id == actor.tenant_id, JournalEntry.posted.is_(True),
        JournalEntry.approval_status == "approved", JournalEntry.entry_date.is_not(None)))).all()
    matched = 0
    ambiguous = 0
    for line in lines:
        candidates = []
        for journal in journals:
            if journal.entry_date and abs((journal.entry_date - line.transaction_date).days) > 3:
                continue
            net = await db.scalar(select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0)).where(
                JournalLine.journal_entry_id == journal.id, JournalLine.account_id == statement.account_id))
            if net is None or abs(float(net) - float(line.amount)) > 0.01:
                continue
            haystack = f"{journal.description} {journal.reference_type} {journal.reference_id}".lower()
            token_match = line.reference.lower() in haystack or line.description.lower() in haystack
            candidates.append((token_match, journal))
        candidates.sort(key=lambda item: item[0], reverse=True)
        if candidates and (len(candidates) == 1 or candidates[0][0] > candidates[1][0]):
            line.matched_journal_id = candidates[0][1].id
            line.matched_by_user_id = actor.user_id
            matched += 1
        elif candidates:
            ambiguous += 1
    await db.commit()
    return {"matched": matched, "ambiguous": ambiguous, "unmatched": len(lines) - matched}


@router.post("/bank-statements/{statement_id}/lines/{line_id}/confirm")
async def confirm_bank_match(statement_id: uuid.UUID, line_id: uuid.UUID,
                             journal_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                             db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.manage")
    line = await db.scalar(select(BankStatementLine).where(
        BankStatementLine.id == line_id, BankStatementLine.statement_id == statement_id))
    statement = await db.scalar(select(BankStatement).where(
        BankStatement.id == statement_id, BankStatement.tenant_id == actor.tenant_id))
    journal = await db.scalar(select(JournalEntry).where(
        JournalEntry.id == journal_id, JournalEntry.tenant_id == actor.tenant_id,
        JournalEntry.posted.is_(True), JournalEntry.approval_status == "approved"))
    if not line or not statement or statement.status != "open" or not journal:
        raise HTTPException(404, "statement line or posted journal not found")
    net = await db.scalar(select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0)).where(
        JournalLine.journal_entry_id == journal.id, JournalLine.account_id == statement.account_id))
    if abs(float(net or 0) - float(line.amount)) > 0.01:
        raise HTTPException(409, "journal amount does not equal the statement line")
    line.matched_journal_id, line.matched_by_user_id = journal.id, actor.user_id
    await db.commit()
    return {"id": str(line.id), "matched_journal_id": str(journal.id), "matched": True}


@router.get("/accounts")
async def list_accounts(actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.read")
    accounts = (await db.scalars(select(Account).where(
        Account.tenant_id == actor.tenant_id).order_by(Account.code))).all()
    return [{"id": str(item.id), "code": item.code, "name": item.name,
             "account_type": item.account_type} for item in accounts]


@router.post("/accounts")
async def add_account(data: AccountCreate, actor: CurrentActor = Depends(current_actor),
                      db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.manage")
    try:
        record = await create_account(db, actor.tenant_id, data.model_dump())
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(db, actor.tenant_id, "account.created", "account", str(record.id),
                {"code": record.code, "name": record.name}, str(actor.user_id))
    await db.commit()
    return {"id": str(record.id), "code": record.code, "name": record.name,
            "account_type": record.account_type}


@router.post("/journals")
async def add_journal(data: JournalCreate, actor: CurrentActor = Depends(current_actor),
                      db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.post")
    try:
        entry = await post_journal(db, actor.tenant_id, data.model_dump(mode="json"), actor.user_id)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await audit(db, actor.tenant_id, "journal.submitted", "journal_entry", str(entry.id),
                {"description": entry.description}, str(actor.user_id))
    await db.commit()
    return {"id": str(entry.id), "description": entry.description, "posted": entry.posted,
            "approval_status": entry.approval_status}


@router.post("/periods")
async def add_period(data: FiscalPeriodCreate, actor: CurrentActor = Depends(current_actor),
                     db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.period.manage")
    try:
        period = await create_fiscal_period(db, actor.tenant_id, data.model_dump())
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(period.id), "name": period.name, "starts_on": period.starts_on.isoformat(),
            "ends_on": period.ends_on.isoformat(), "status": period.status}


@router.get("/periods")
async def list_periods(actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.read")
    periods = (await db.scalars(select(FiscalPeriod).where(
        FiscalPeriod.tenant_id == actor.tenant_id).order_by(FiscalPeriod.starts_on.desc()))).all()
    return [{"id": str(item.id), "name": item.name, "starts_on": item.starts_on.isoformat(),
             "ends_on": item.ends_on.isoformat(), "status": item.status,
             "closed_at": item.closed_at.isoformat() if item.closed_at else None} for item in periods]


@router.post("/periods/{period_id}/close")
async def close_period(period_id: uuid.UUID, data: FiscalPeriodClose,
                       actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.period.manage")
    try:
        period = await close_fiscal_period(db, actor.tenant_id, period_id, actor.user_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(db, actor.tenant_id, "fiscal_period.closed", "fiscal_period", str(period.id),
                {"name": period.name, "closed_at": period.closed_at.isoformat()}, str(actor.user_id),
                reason=data.closing_note)
    await db.commit()
    return {"id": str(period.id), "status": period.status, "closed_at": period.closed_at.isoformat()}


@router.post("/journals/{journal_id}/approve")
async def approve(journal_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.approve")
    try:
        entry = await approve_journal(db, actor.tenant_id, journal_id, actor.user_id)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await audit(db, actor.tenant_id, "journal.approved", "journal_entry", str(entry.id),
                {"approved_by": str(actor.user_id)}, str(actor.user_id))
    await db.commit()
    return {"id": str(entry.id), "status": entry.approval_status, "posted": entry.posted}


@router.post("/journals/{journal_id}/reverse")
async def reverse(journal_id: uuid.UUID, data: JournalReversalCreate,
                  actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.post")
    try:
        entry = await reverse_journal(db, actor.tenant_id, journal_id, data.reason, actor.user_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(db, actor.tenant_id, "journal.reversed", "journal_entry", str(journal_id),
                {"reversal_journal_id": str(entry.id)}, str(actor.user_id), reason=data.reason)
    await db.commit()
    return {"id": str(entry.id), "reversal_of_id": str(entry.reversal_of_id), "posted": entry.posted}


@router.post("/payables")
async def add_payable(data: LedgerDocumentCreate, actor: CurrentActor = Depends(current_actor),
                      db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.payables.manage")
    if not data.supplier_id:
        raise HTTPException(400, "supplier_id is required")
    record = await create_payable(db, actor.tenant_id, data.model_dump())
    await db.commit()
    return {"id": str(record.id), "reference": record.reference, "amount": str(record.amount),
            "status": record.status}


@router.get("/payables")
async def list_payables(actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.read")
    records = (await db.scalars(select(Payable).where(
        Payable.tenant_id == actor.tenant_id).order_by(Payable.created_at.desc()))).all()
    return [{"id": str(item.id), "reference": item.reference, "amount": str(item.amount),
             "paid_amount": str(item.paid_amount), "status": item.status,
             "due_date": item.due_date.isoformat() if item.due_date else None,
             "source_type": item.source_type} for item in records]


@router.post("/payables/{payable_id}/settlements")
async def settle_payable_document(payable_id: uuid.UUID, data: LedgerSettlementCreate,
                                  actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.payables.manage")
    try:
        record = await settle_payable(db, actor.tenant_id, payable_id, data.model_dump(mode="json"), actor.user_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(db, actor.tenant_id, "payable.settled", "payable", str(payable_id),
                {"amount": str(record.amount), "reference": record.reference,
                 "journal_entry_id": str(record.journal_entry_id)}, str(actor.user_id))
    await db.commit()
    return {"id": str(record.id), "amount": str(record.amount), "journal_entry_id": str(record.journal_entry_id)}


@router.post("/receivables")
async def add_receivable(data: LedgerDocumentCreate, actor: CurrentActor = Depends(current_actor),
                         db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.receivables.manage")
    if not data.customer_id:
        raise HTTPException(400, "customer_id is required")
    record = await create_receivable(db, actor.tenant_id, data.model_dump())
    await db.commit()
    return {"id": str(record.id), "reference": record.reference, "amount": str(record.amount),
            "status": record.status}


@router.get("/receivables")
async def list_receivables(actor: CurrentActor = Depends(current_actor),
                           db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.read")
    records = (await db.scalars(select(Receivable).where(
        Receivable.tenant_id == actor.tenant_id).order_by(Receivable.created_at.desc()))).all()
    return [{"id": str(item.id), "reference": item.reference, "amount": str(item.amount),
             "received_amount": str(item.received_amount), "status": item.status,
             "due_date": item.due_date.isoformat() if item.due_date else None,
             "source_type": item.source_type} for item in records]


@router.post("/receivables/{receivable_id}/settlements")
async def settle_receivable_document(receivable_id: uuid.UUID, data: LedgerSettlementCreate,
                                     actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.receivables.manage")
    try:
        record = await settle_receivable(db, actor.tenant_id, receivable_id, data.model_dump(mode="json"), actor.user_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    await audit(db, actor.tenant_id, "receivable.settled", "receivable", str(receivable_id),
                {"amount": str(record.amount), "reference": record.reference,
                 "journal_entry_id": str(record.journal_entry_id)}, str(actor.user_id))
    await db.commit()
    return {"id": str(record.id), "amount": str(record.amount), "journal_entry_id": str(record.journal_entry_id)}


@router.get("/journals")
async def list_journals(actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.read")
    entries = (await db.scalars(select(JournalEntry).where(
        JournalEntry.tenant_id == actor.tenant_id).order_by(JournalEntry.created_at.desc()))).all()
    return [{"id": str(item.id), "reference_type": item.reference_type,
             "reference_id": str(item.reference_id), "description": item.description,
             "entry_date": item.entry_date.isoformat() if item.entry_date else None,
             "approval_status": item.approval_status, "reversed_by_id": str(item.reversed_by_id)
             if item.reversed_by_id else None, "posted": item.posted, "created_at": item.created_at.isoformat()}
            for item in entries]


@router.get("/general-ledger")
async def general_ledger(
    account_id: uuid.UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Return posted journal lines as a drill-down General Ledger register."""
    await authorize(db, actor, "accounting.read")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(400, "from_date must not be after to_date")
    statement = select(JournalLine, Account, JournalEntry).join(
        Account, Account.id == JournalLine.account_id).join(
        JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).where(
            Account.tenant_id == actor.tenant_id,
            JournalEntry.tenant_id == actor.tenant_id,
            JournalEntry.posted.is_(True),
            JournalEntry.approval_status == "approved",
        )
    if account_id:
        statement = statement.where(Account.id == account_id)
    if from_date:
        statement = statement.where(JournalEntry.entry_date >= from_date)
    if to_date:
        statement = statement.where(JournalEntry.entry_date <= to_date)
    rows = (await db.execute(statement.order_by(
        Account.code, JournalEntry.entry_date, JournalEntry.created_at, JournalLine.id))).all()
    balances: dict[uuid.UUID, object] = {}
    items = []
    for line, account_record, entry in rows:
        balance = balances.get(account_record.id, 0) + line.debit - line.credit
        balances[account_record.id] = balance
        items.append({
            "journal_id": str(entry.id), "entry_date": entry.entry_date.isoformat() if entry.entry_date else None,
            "reference_type": entry.reference_type, "reference_id": str(entry.reference_id),
            "description": entry.description, "account_id": str(account_record.id),
            "account_code": account_record.code, "account_name": account_record.name,
            "account_type": account_record.account_type, "debit": str(line.debit),
            "credit": str(line.credit), "balance": str(balance),
        })
    return {"items": items}


@router.get("/reports/trial-balance")
async def get_trial_balance(actor: CurrentActor = Depends(current_actor),
                            db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    return {"items": await trial_balance(db, actor.tenant_id)}


@router.get("/reports/financial-statements")
async def get_financial_statements(actor: CurrentActor = Depends(current_actor),
                                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "reports.read")
    return await financial_statements(db, actor.tenant_id)


@router.get("/dashboard")
async def accounting_dashboard(actor: CurrentActor = Depends(current_actor),
                               db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.read")
    payables = (await db.scalars(select(Payable).where(Payable.tenant_id == actor.tenant_id))).all()
    receivables = (await db.scalars(select(Receivable).where(Receivable.tenant_id == actor.tenant_id))).all()
    journals = (await db.scalars(select(JournalEntry).where(
        JournalEntry.tenant_id == actor.tenant_id))).all()
    return {"open_payables": str(sum((item.amount - item.paid_amount for item in payables), start=0)),
            "open_receivables": str(sum((item.amount - item.received_amount for item in receivables), start=0)),
            "unposted_journals": sum(1 for item in journals if not item.posted),
            "pending_approval_journals": sum(1 for item in journals if item.approval_status == "pending")}
