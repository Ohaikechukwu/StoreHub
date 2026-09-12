"""One-to-one, exact-amount reconciliation within a tenant and bank account."""

from decimal import Decimal

from sqlalchemy import func, select

from app.models.accounting import (
    Account,
    BankStatement,
    BankStatementLine,
    JournalEntry,
    JournalLine,
)
from app.services.accounting_reports import effective_date


async def validate_statement_continuity(db, tenant_id, account_id, statement_date,
                                        opening_balance):
    """A statement must start where the account's previous statement ended (M10).

    Without this, a fabricated opening balance passes reconciliation as long
    as its internal arithmetic ties. The first statement for an account is
    accepted as-is and should tie to the book balance at review.
    """
    previous = await db.scalar(
        select(BankStatement)
        .where(
            BankStatement.tenant_id == tenant_id,
            BankStatement.account_id == account_id,
            BankStatement.statement_date <= statement_date,
        )
        .order_by(BankStatement.statement_date.desc(), BankStatement.created_at.desc())
        .limit(1)
    )
    if previous and Decimal(previous.closing_balance) != Decimal(opening_balance):
        raise ValueError(
            "opening balance must continue from the previous statement closing balance "
            f"({previous.closing_balance})"
        )


async def locked_statement(db, tenant_id, statement_id):
    statement = await db.scalar(
        select(BankStatement).where(
            BankStatement.id == statement_id, BankStatement.tenant_id == tenant_id
        )
    )
    if not statement:
        raise ValueError("bank statement not found")
    # Serialize matching across ALL statements using the same account.
    bank_account = await db.scalar(
        select(Account)
        .where(Account.id == statement.account_id, Account.tenant_id == tenant_id)
        .with_for_update()
    )
    if not bank_account or bank_account.account_type != "asset" or not bank_account.active:
        raise ValueError("statement account is inactive or outside this workspace")
    await db.refresh(statement)
    if statement.status != "open":
        raise ValueError("only an open bank statement can be changed")
    return statement


async def used_journals(db, statement, exclude_line=None):
    query = (
        select(BankStatementLine.matched_journal_id)
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .where(
            BankStatement.tenant_id == statement.tenant_id,
            BankStatement.account_id == statement.account_id,
            BankStatementLine.matched_journal_id.is_not(None),
        )
    )
    if exclude_line:
        query = query.where(BankStatementLine.id != exclude_line)
    return set((await db.scalars(query)).all())


async def auto_match(db, tenant_id, statement_id, user_id):
    statement = await locked_statement(db, tenant_id, statement_id)
    lines = (
        await db.scalars(
            select(BankStatementLine)
            .where(
                BankStatementLine.statement_id == statement.id,
                BankStatementLine.matched_journal_id.is_(None),
            )
            .order_by(BankStatementLine.transaction_date, BankStatementLine.id)
        )
    ).all()
    rows = (
        await db.execute(
            select(JournalEntry, func.sum(JournalLine.debit - JournalLine.credit))
            .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
            .where(
                JournalEntry.tenant_id == tenant_id,
                JournalEntry.posted.is_(True),
                JournalEntry.approval_status == "approved",
                JournalEntry.reversed_by_id.is_(None),
                JournalLine.account_id == statement.account_id,
                effective_date() <= statement.statement_date,
            )
            .group_by(JournalEntry.id)
        )
    ).all()
    used = await used_journals(db, statement)
    matched = ambiguous = 0
    for line in lines:
        candidates = []
        for journal, amount in rows:
            when = journal.entry_date or journal.created_at.date()
            if (
                journal.id in used
                or Decimal(amount) != Decimal(line.amount)
                or abs((when - line.transaction_date).days) > 3
            ):
                continue
            text = f"{journal.description} {journal.reference_type} {journal.reference_id}".lower()
            token = bool(line.reference.strip() and line.reference.strip().lower() in text)
            candidates.append((token, journal.id))
        candidates.sort(key=lambda item: item[0], reverse=True)
        if candidates and (len(candidates) == 1 or candidates[0][0] > candidates[1][0]):
            line.matched_journal_id, line.matched_by_user_id = candidates[0][1], user_id
            used.add(candidates[0][1])
            matched += 1
        elif candidates:
            ambiguous += 1
    return {"matched": matched, "ambiguous": ambiguous, "unmatched": len(lines) - matched}


async def confirm_match(db, tenant_id, statement_id, line_id, journal_id, user_id):
    statement = await locked_statement(db, tenant_id, statement_id)
    line = await db.scalar(
        select(BankStatementLine).where(
            BankStatementLine.id == line_id, BankStatementLine.statement_id == statement.id
        )
    )
    journal = await db.scalar(
        select(JournalEntry).where(
            JournalEntry.id == journal_id,
            JournalEntry.tenant_id == tenant_id,
            JournalEntry.posted.is_(True),
            JournalEntry.approval_status == "approved",
            JournalEntry.reversed_by_id.is_(None),
            effective_date() <= statement.statement_date,
        )
    )
    if not line or not journal or not line.amount:
        raise ValueError("statement line or eligible posted journal not found")
    if line.matched_journal_id and line.matched_journal_id != journal.id:
        raise ValueError("this statement line is already matched")
    if journal.id in await used_journals(db, statement, line.id):
        raise ValueError("this journal is already matched to another statement line")
    net = await db.scalar(
        select(func.sum(JournalLine.debit - JournalLine.credit)).where(
            JournalLine.journal_entry_id == journal.id,
            JournalLine.account_id == statement.account_id,
        )
    )
    if net is None or Decimal(net) != Decimal(line.amount):
        raise ValueError("journal amount must exactly equal the statement line")
    line.matched_journal_id, line.matched_by_user_id = journal.id, user_id
    return line


async def reconcile_statement(db, tenant_id, statement_id):
    statement = await locked_statement(db, tenant_id, statement_id)
    lines = (
        await db.scalars(
            select(BankStatementLine).where(BankStatementLine.statement_id == statement.id)
        )
    ).all()
    if any(not line.matched_journal_id for line in lines):
        raise ValueError("match every statement line before reconciliation")
    if (
        statement.opening_balance + sum((line.amount for line in lines), Decimal(0))
        != statement.closing_balance
    ):
        raise ValueError("opening balance plus statement movements does not equal closing balance")
    # Validate again: no tolerance or reuse can be introduced by old records.
    for line in lines:
        await confirm_match(
            db, tenant_id, statement.id, line.id, line.matched_journal_id, line.matched_by_user_id
        )
    statement.status = "reconciled"
    return statement
