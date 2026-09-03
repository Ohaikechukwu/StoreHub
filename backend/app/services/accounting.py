import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounting import (Account, FiscalPeriod, JournalEntry, JournalLine, LedgerSettlement,
                                   Payable, Receivable)
from app.services.common import account, money


async def create_account(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any]) -> Account:
    existing = await db.scalar(select(Account).where(
        Account.tenant_id == tenant_id, Account.code == payload["code"]))
    if existing:
        raise ValueError("account code already exists")
    record = Account(tenant_id=tenant_id, code=payload["code"], name=payload["name"],
                     account_type=payload["account_type"])
    db.add(record)
    await db.flush()
    return record


async def post_journal(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any],
                       created_by_user_id: uuid.UUID) -> JournalEntry:
    lines = payload.get("lines", [])
    debit = sum((Decimal(str(item.get("debit", 0))) for item in lines), Decimal("0"))
    credit = sum((Decimal(str(item.get("credit", 0))) for item in lines), Decimal("0"))
    if not lines or debit <= 0 or debit != credit:
        raise ValueError("journal must have balanced positive debit and credit totals")
    if any(bool(Decimal(str(item.get("debit", 0)))) == bool(Decimal(str(item.get("credit", 0))))
           for item in lines):
        raise ValueError("each journal line must contain either a debit or a credit")
    account_ids = [uuid.UUID(str(item["account_id"])) for item in lines]
    accounts = (await db.scalars(select(Account).where(
        Account.tenant_id == tenant_id, Account.id.in_(account_ids)))).all()
    if len(accounts) != len(set(account_ids)):
        raise ValueError("journal contains an account outside this tenant")
    if any(not item.active for item in accounts):
        raise ValueError("journal contains an inactive account")
    if any(not item.allow_manual_posting for item in accounts):
        raise ValueError("manual journals cannot post directly to a protected system account")
    entry_date = payload.get("entry_date") or date.today()
    if isinstance(entry_date, str):
        entry_date = date.fromisoformat(entry_date)
    period_id = payload.get("period_id")
    if period_id:
        period = await db.scalar(select(FiscalPeriod).where(
            FiscalPeriod.id == uuid.UUID(str(period_id)), FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.status == "open", FiscalPeriod.starts_on <= entry_date,
            FiscalPeriod.ends_on >= entry_date))
        if not period:
            raise ValueError("fiscal period is not open for the journal date")
    else:
        period = await db.scalar(select(FiscalPeriod).where(
            FiscalPeriod.tenant_id == tenant_id, FiscalPeriod.status == "open",
            FiscalPeriod.starts_on <= entry_date, FiscalPeriod.ends_on >= entry_date).limit(1))
        if not period:
            raise ValueError("create an open fiscal period covering the journal date")
        period_id = period.id
    entry = JournalEntry(tenant_id=tenant_id, reference_type=payload["reference_type"],
                         reference_id=uuid.UUID(str(payload["reference_id"]))
                         if payload.get("reference_id") else uuid.uuid4(),
                         description=payload["description"], entry_date=entry_date,
                         period_id=uuid.UUID(str(period_id)) if period_id else None,
                         created_by_user_id=created_by_user_id,
                         approval_status="pending", posted=False)
    db.add(entry)
    await db.flush()
    for item in lines:
        db.add(JournalLine(journal_entry_id=entry.id,
                           account_id=uuid.UUID(str(item["account_id"])),
                           debit=Decimal(str(item.get("debit", 0))),
                           credit=Decimal(str(item.get("credit", 0)))))
    return entry


async def trial_balance(db: AsyncSession, tenant_id: uuid.UUID) -> list[dict[str, str]]:
    rows = (await db.execute(select(Account, JournalLine).join(
        JournalLine, JournalLine.account_id == Account.id).join(
        JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).where(
            Account.tenant_id == tenant_id, JournalEntry.tenant_id == tenant_id,
            JournalEntry.posted.is_(True), JournalEntry.approval_status == "approved"))).all()
    totals: dict[uuid.UUID, list[Decimal]] = {}
    accounts: dict[uuid.UUID, Account] = {}
    for account_record, line in rows:
        accounts[account_record.id] = account_record
        current = totals.setdefault(account_record.id, [Decimal("0"), Decimal("0")])
        current[0] += Decimal(line.debit or 0)
        current[1] += Decimal(line.credit or 0)
    return [{"account_id": str(record.id), "code": record.code, "name": record.name,
             "account_type": record.account_type, "debit": str(totals[record.id][0]),
             "credit": str(totals[record.id][1]),
             "balance": str(totals[record.id][0] - totals[record.id][1])}
            for record in sorted(accounts.values(), key=lambda item: item.code)]


async def create_fiscal_period(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any]):
    if payload["ends_on"] <= payload["starts_on"]:
        raise ValueError("fiscal period end must be after start")
    overlap = await db.scalar(select(FiscalPeriod.id).where(
        FiscalPeriod.tenant_id == tenant_id,
        FiscalPeriod.starts_on <= payload["ends_on"], FiscalPeriod.ends_on >= payload["starts_on"],
    ).limit(1))
    if overlap:
        raise ValueError("fiscal periods cannot overlap")
    record = FiscalPeriod(tenant_id=tenant_id, **payload)
    db.add(record)
    await db.flush()
    return record


async def approve_journal(db: AsyncSession, tenant_id: uuid.UUID, journal_id: uuid.UUID,
                          approver_id: uuid.UUID):
    entry = await db.scalar(select(JournalEntry).where(
        JournalEntry.id == journal_id, JournalEntry.tenant_id == tenant_id))
    if not entry or entry.approval_status != "pending":
        raise ValueError("journal is not awaiting approval")
    if entry.created_by_user_id == approver_id:
        raise ValueError("a journal requires independent approval")
    period = await db.scalar(select(FiscalPeriod).where(
        FiscalPeriod.id == entry.period_id, FiscalPeriod.tenant_id == tenant_id,
        FiscalPeriod.status == "open"))
    if not period:
        raise ValueError("journal fiscal period is not open")
    entry.approval_status = "approved"
    entry.approved_by = approver_id
    entry.posted = True
    entry.posted_at = datetime.now(timezone.utc)
    return entry


async def close_fiscal_period(db: AsyncSession, tenant_id: uuid.UUID, period_id: uuid.UUID,
                              closed_by_user_id: uuid.UUID) -> FiscalPeriod:
    period = await db.scalar(select(FiscalPeriod).where(
        FiscalPeriod.id == period_id, FiscalPeriod.tenant_id == tenant_id).with_for_update())
    if not period or period.status != "open":
        raise ValueError("fiscal period is not open")
    pending = await db.scalar(select(JournalEntry.id).where(
        JournalEntry.tenant_id == tenant_id,
        or_(JournalEntry.period_id == period.id, and_(JournalEntry.entry_date >= period.starts_on,
                                                       JournalEntry.entry_date <= period.ends_on)),
        or_(JournalEntry.posted.is_(False), JournalEntry.approval_status != "approved"),
    ).limit(1))
    if pending:
        raise ValueError("approve or reverse all pending journals before closing this fiscal period")
    period.status, period.closed_at, period.closed_by_user_id = "closed", datetime.now(timezone.utc), closed_by_user_id
    return period


async def reverse_journal(db: AsyncSession, tenant_id: uuid.UUID, journal_id: uuid.UUID,
                          reason: str, user_id: uuid.UUID) -> JournalEntry:
    entry = await db.scalar(select(JournalEntry).where(
        JournalEntry.id == journal_id, JournalEntry.tenant_id == tenant_id).with_for_update())
    if not entry or not entry.posted or entry.approval_status != "approved":
        raise ValueError("only an approved posted journal can be reversed")
    if entry.reversed_by_id or entry.reversal_of_id:
        raise ValueError("journal is already reversed or is itself a reversal")
    period = await db.scalar(select(FiscalPeriod).where(
        FiscalPeriod.id == entry.period_id, FiscalPeriod.tenant_id == tenant_id, FiscalPeriod.status == "open"))
    if not period:
        raise ValueError("journal can only be reversed while its fiscal period is open")
    lines = (await db.scalars(select(JournalLine).where(JournalLine.journal_entry_id == entry.id))).all()
    if not lines:
        raise ValueError("journal has no lines")
    reversal = JournalEntry(
        tenant_id=tenant_id, reference_type="journal_reversal", reference_id=entry.id,
        description=f"Reversal of {entry.description}", entry_date=entry.entry_date or date.today(),
        posted=True, posted_at=datetime.now(timezone.utc), approval_status="approved",
        created_by_user_id=user_id, approved_by=user_id, period_id=entry.period_id,
        reversal_of_id=entry.id, reversal_reason=reason,
    )
    db.add(reversal)
    await db.flush()
    for line in lines:
        db.add(JournalLine(journal_entry_id=reversal.id, account_id=line.account_id,
                           debit=line.credit, credit=line.debit))
    entry.reversed_by_id, entry.reversal_reason = reversal.id, reason
    return reversal


async def create_payable(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any]):
    record = Payable(tenant_id=tenant_id, **payload)
    db.add(record)
    await db.flush()
    return record


async def create_receivable(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any]):
    record = Receivable(tenant_id=tenant_id, **payload)
    db.add(record)
    await db.flush()
    return record


async def _settlement_account(db: AsyncSession, tenant_id: uuid.UUID, account_id: uuid.UUID) -> Account:
    account_record = await db.scalar(select(Account).where(
        Account.id == account_id, Account.tenant_id == tenant_id, Account.active.is_(True)))
    if not account_record or account_record.account_type != "asset":
        raise ValueError("select an active cash, bank, or settlement asset account")
    return account_record


async def _open_period_for(db: AsyncSession, tenant_id: uuid.UUID, when: date) -> FiscalPeriod:
    period = await db.scalar(select(FiscalPeriod).where(
        FiscalPeriod.tenant_id == tenant_id, FiscalPeriod.status == "open",
        FiscalPeriod.starts_on <= when, FiscalPeriod.ends_on >= when).limit(1))
    if not period:
        raise ValueError("create an open fiscal period covering the transaction date")
    return period


async def settle_payable(db: AsyncSession, tenant_id: uuid.UUID, payable_id: uuid.UUID,
                         payload: dict[str, Any], user_id: uuid.UUID) -> LedgerSettlement:
    document = await db.scalar(select(Payable).where(
        Payable.id == payable_id, Payable.tenant_id == tenant_id).with_for_update())
    if not document or document.status in {"paid", "voided"}:
        raise ValueError("payable is not available for settlement")
    amount = Decimal(str(payload["amount"]))
    outstanding = Decimal(document.amount) - Decimal(document.paid_amount or 0)
    if amount <= 0 or amount > outstanding:
        raise ValueError("settlement exceeds the payable balance")
    paid_on = payload["settled_on"]
    paid_on = date.fromisoformat(paid_on) if isinstance(paid_on, str) else paid_on
    source = await _settlement_account(db, tenant_id, uuid.UUID(str(payload["payment_account_id"])))
    period = await _open_period_for(db, tenant_id, paid_on)
    payable_account = await account(db, tenant_id, "2000", "Accounts payable", "liability", is_system=True,
                                    allow_manual_posting=False)
    journal = JournalEntry(tenant_id=tenant_id, reference_type="payable_settlement", reference_id=document.id,
                           description=f"Payable {document.reference}: {payload['reference']}", entry_date=paid_on,
                           posted=True, posted_at=datetime.now(timezone.utc), approval_status="approved",
                           created_by_user_id=user_id, approved_by=user_id, period_id=period.id)
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=payable_account.id, debit=amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=source.id, debit=0, credit=amount))
    document.paid_amount = money(Decimal(document.paid_amount or 0) + amount)
    document.status = "paid" if document.paid_amount >= document.amount else "partially_paid"
    record = LedgerSettlement(tenant_id=tenant_id, payable_id=document.id, amount=amount, settled_on=paid_on,
                              payment_account_id=source.id, reference=payload["reference"],
                              journal_entry_id=journal.id, created_by_user_id=user_id)
    db.add(record)
    await db.flush()
    return record


async def settle_receivable(db: AsyncSession, tenant_id: uuid.UUID, receivable_id: uuid.UUID,
                            payload: dict[str, Any], user_id: uuid.UUID) -> LedgerSettlement:
    document = await db.scalar(select(Receivable).where(
        Receivable.id == receivable_id, Receivable.tenant_id == tenant_id).with_for_update())
    if not document or document.status in {"paid", "voided"}:
        raise ValueError("receivable is not available for settlement")
    amount = Decimal(str(payload["amount"]))
    outstanding = Decimal(document.amount) - Decimal(document.received_amount or 0)
    if amount <= 0 or amount > outstanding:
        raise ValueError("settlement exceeds the receivable balance")
    settled_on = payload["settled_on"]
    settled_on = date.fromisoformat(settled_on) if isinstance(settled_on, str) else settled_on
    source = await _settlement_account(db, tenant_id, uuid.UUID(str(payload["payment_account_id"])))
    period = await _open_period_for(db, tenant_id, settled_on)
    receivable_account = await account(db, tenant_id, "1100", "Accounts receivable", "asset", is_system=True,
                                       allow_manual_posting=False)
    journal = JournalEntry(tenant_id=tenant_id, reference_type="receivable_settlement", reference_id=document.id,
                           description=f"Receivable {document.reference}: {payload['reference']}", entry_date=settled_on,
                           posted=True, posted_at=datetime.now(timezone.utc), approval_status="approved",
                           created_by_user_id=user_id, approved_by=user_id, period_id=period.id)
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=source.id, debit=amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable_account.id, debit=0, credit=amount))
    document.received_amount = money(Decimal(document.received_amount or 0) + amount)
    document.status = "paid" if document.received_amount >= document.amount else "partially_paid"
    record = LedgerSettlement(tenant_id=tenant_id, receivable_id=document.id, amount=amount,
                              settled_on=settled_on, payment_account_id=source.id,
                              reference=payload["reference"], journal_entry_id=journal.id,
                              created_by_user_id=user_id)
    db.add(record)
    await db.flush()
    return record


async def financial_statements(db: AsyncSession, tenant_id: uuid.UUID) -> dict[str, Any]:
    balance = await trial_balance(db, tenant_id)
    income = [item for item in balance if item["account_type"] in {"income", "revenue"}]
    expenses = [item for item in balance if item["account_type"] == "expense"]
    assets = [item for item in balance if item["account_type"] == "asset"]
    liabilities = [item for item in balance if item["account_type"] == "liability"]
    equity = [item for item in balance if item["account_type"] == "equity"]
    def total(items):
        return str(sum((Decimal(item["balance"]) for item in items), Decimal("0")))
    income_total, expense_total = -Decimal(total(income)), Decimal(total(expenses))
    return {"profit_and_loss": {"income": income, "expenses": expenses,
                                "net_profit": str(income_total - expense_total)},
            "balance_sheet": {"assets": assets, "liabilities": liabilities, "equity": equity,
                              "total_assets": total(assets), "total_liabilities": total(liabilities)},
            "cash_flow": {"operating_net": str(Decimal(total(income)) - Decimal(total(expenses)))}}

__all__ = ["account", "approve_journal", "close_fiscal_period", "create_account",
           "create_fiscal_period", "create_payable", "create_receivable", "financial_statements",
           "post_journal", "reverse_journal", "settle_payable", "settle_receivable", "trial_balance"]
    
