"""Regression tests use isolated in-memory ledgers, never a workspace database."""

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.models.accounting import (
    Account,
    BankStatement,
    BankStatementLine,
    FiscalPeriod,
    JournalEntry,
    JournalLine,
)
from app.models.base import Base
from app.models.organization import Tenant, TenantSettings
from app.models.purchasing import Supplier
from app.models.store import Customer
from app.schemas.accounting import JournalLineCreate
from app.services.accounting import (
    approve_journal,
    close_fiscal_period,
    create_account,
    create_payable,
    create_receivable,
    exact_money,
    post_journal,
    reverse_journal,
    settle_payable,
)
from app.services.accounting_reports import financial_statements, general_ledger, trial_balance
from app.services.bank_reconciliation import auto_match, confirm_match, reconcile_statement


@pytest_asyncio.fixture
async def ledger():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Ledger test", slug=str(uuid.uuid4()))
        other = Tenant(name="Other tenant", slug=str(uuid.uuid4()))
        db.add_all([tenant, other])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, timezone="Africa/Lagos"))
        accounts = {}
        for code, kind in [
            ("1000", "asset"),
            ("1200", "asset"),
            ("2000", "liability"),
            ("3000", "equity"),
            ("4000", "income"),
            ("5100", "expense"),
        ]:
            accounts[code] = Account(tenant_id=tenant.id, code=code, name=code, account_type=kind)
            db.add(accounts[code])
        period = FiscalPeriod(
            tenant_id=tenant.id, name="2026", starts_on=date(2026, 1, 1), ends_on=date(2026, 12, 31)
        )
        supplier = Supplier(tenant_id=tenant.id, code="SUP", name="Supplier")
        customer = Customer(tenant_id=tenant.id, customer_number="CUS", name="Customer")
        db.add_all([period, supplier, customer])
        await db.commit()
        yield db, tenant, other, accounts, period, supplier, customer
    await engine.dispose()


async def posted(db, tenant, accounts, debit, credit, amount, when, source="manual"):
    entry = JournalEntry(
        tenant_id=tenant.id,
        reference_type=source,
        reference_id=uuid.uuid4(),
        description="Fixture",
        entry_date=when,
        posted=True,
        approval_status="approved",
    )
    db.add(entry)
    await db.flush()
    db.add_all(
        [
            JournalLine(
                journal_entry_id=entry.id,
                account_id=accounts[debit].id,
                debit=Decimal(amount),
                credit=0,
            ),
            JournalLine(
                journal_entry_id=entry.id,
                account_id=accounts[credit].id,
                debit=0,
                credit=Decimal(amount),
            ),
        ]
    )
    await db.flush()
    return entry


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-Infinity", "0.001", "1000000000000"])
def test_invalid_money_is_rejected(amount):
    with pytest.raises(ValueError):
        exact_money(amount)


def test_schema_rejects_precision_that_would_unbalance_persisted_lines():
    with pytest.raises(ValueError):
        JournalLineCreate(account_id=uuid.uuid4(), debit="0.005")


@pytest.mark.asyncio
async def test_filtered_ledger_includes_opening_and_trial_shows_net_balances(ledger):
    db, tenant, _, accounts, *_ = ledger
    await posted(db, tenant, accounts, "1000", "3000", "100.00", date(2026, 1, 2))
    await posted(db, tenant, accounts, "5100", "1000", "20.00", date(2026, 2, 2))
    gl = await general_ledger(
        db, tenant.id, accounts["1000"].id, date(2026, 2, 1), date(2026, 2, 28)
    )
    assert Decimal(gl["opening_balances"][str(accounts["1000"].id)]) == 100
    assert Decimal(gl["items"][0]["balance"]) == 80
    tb = await trial_balance(db, tenant.id, date(2026, 2, 1), date(2026, 2, 28))
    cash = next(row for row in tb if row["code"] == "1000")
    assert Decimal(cash["debit"]) == 80 and Decimal(cash["credit"]) == 0
    assert sum(Decimal(r["debit"]) - Decimal(r["credit"]) for r in tb) == 0


@pytest.mark.asyncio
async def test_statements_use_period_profit_and_cumulative_position(ledger):
    db, tenant, _, accounts, *_ = ledger
    await posted(db, tenant, accounts, "1000", "3000", "100", date(2026, 1, 2))
    await posted(db, tenant, accounts, "1000", "4000", "50", date(2026, 1, 3))
    await posted(db, tenant, accounts, "5100", "1000", "20", date(2026, 2, 2))
    fs = await financial_statements(db, tenant.id, date(2026, 2, 1), date(2026, 2, 28))
    assert Decimal(fs["profit_and_loss"]["net_profit"]) == -20
    assert Decimal(fs["balance_sheet"]["total_assets"]) == 130
    assert Decimal(fs["balance_sheet"]["unclosed_earnings"]) == 30
    assert fs["balance_sheet"]["balanced"]
    assert fs["cash_flow"]["operating_net"] is None
    assert Decimal(fs["cash_movement"]["net_change"]) == -20


@pytest.mark.asyncio
async def test_non_cash_income_is_not_reported_as_cash_flow(ledger):
    db, tenant, _, accounts, *_ = ledger
    await posted(db, tenant, accounts, "1200", "4000", "50", date(2026, 1, 3))
    fs = await financial_statements(db, tenant.id, date(2026, 1, 1), date(2026, 1, 31))
    assert Decimal(fs["profit_and_loss"]["net_profit"]) == 50
    assert Decimal(fs["cash_movement"]["net_change"]) == 0


@pytest.mark.asyncio
async def test_legacy_date_is_included_without_rewriting_history(ledger):
    db, tenant, _, accounts, *_ = ledger
    entry = await posted(db, tenant, accounts, "1000", "4000", "10", date(2026, 1, 3))
    await db.execute(
        update(JournalEntry)
        .where(JournalEntry.id == entry.id)
        .values(entry_date=None, created_at=datetime(2026, 1, 3, tzinfo=timezone.utc))
    )
    result = await trial_balance(db, tenant.id, to_date=date(2026, 1, 31))
    assert len(result) == 2


@pytest.mark.asyncio
async def test_operational_postings_cannot_bypass_closed_period(ledger):
    db, tenant, _, accounts, period, *_ = ledger
    await close_fiscal_period(db, tenant.id, period.id, uuid.uuid4())
    await db.commit()
    with pytest.raises(ValueError, match="closed"):
        await posted(db, tenant, accounts, "1000", "4000", "10", date(2026, 1, 2), "sale")
    await db.rollback()


@pytest.mark.asyncio
async def test_undated_operational_entry_gets_business_date_and_posted_time(ledger):
    db, tenant, _, accounts, *_ = ledger
    entry = await posted(db, tenant, accounts, "1000", "4000", "10", None, "sale")
    assert (
        entry.entry_date is not None and entry.period_id is not None and entry.posted_at is not None
    )


@pytest.mark.asyncio
async def test_manual_post_requires_independent_approval_and_cannot_spoof_source(ledger):
    db, tenant, _, accounts, period, *_ = ledger
    maker, approver = uuid.uuid4(), uuid.uuid4()
    entry = await post_journal(
        db,
        tenant.id,
        {
            "reference_type": "sale",
            "description": "Adjustment",
            "entry_date": date(2026, 1, 2),
            "period_id": period.id,
            "requires_approval": False,
            "lines": [
                {"account_id": accounts["1000"].id, "debit": "10"},
                {"account_id": accounts["3000"].id, "credit": "10"},
            ],
        },
        maker,
    )
    await db.flush()
    assert entry.reference_type == "manual" and not entry.posted
    with pytest.raises(ValueError, match="independent"):
        await approve_journal(db, tenant.id, entry.id, maker)
    assert await trial_balance(db, tenant.id) == []
    await approve_journal(db, tenant.id, entry.id, approver)
    await db.flush()
    assert len(await trial_balance(db, tenant.id)) == 2


@pytest.mark.asyncio
async def test_manual_control_account_posting_is_blocked(ledger):
    db, tenant, _, accounts, period, *_ = ledger
    with pytest.raises(ValueError, match="protected"):
        await post_journal(
            db,
            tenant.id,
            {
                "description": "No bypass",
                "entry_date": date(2026, 1, 1),
                "period_id": period.id,
                "lines": [
                    {"account_id": accounts["1200"].id, "debit": "10"},
                    {"account_id": accounts["3000"].id, "credit": "10"},
                ],
            },
            uuid.uuid4(),
        )


@pytest.mark.asyncio
async def test_source_journal_cannot_be_reversed_without_its_business_record(ledger):
    db, tenant, _, accounts, *_ = ledger
    entry = await posted(db, tenant, accounts, "1000", "4000", "10", date(2026, 1, 2), "sale")
    with pytest.raises(ValueError, match="source workflow"):
        await reverse_journal(db, tenant.id, entry.id, "Correction", uuid.uuid4())


@pytest.mark.asyncio
async def test_manual_reversal_preserves_original_and_balances(ledger):
    db, tenant, _, accounts, *_ = ledger
    entry = await posted(db, tenant, accounts, "1000", "4000", "10", date(2026, 1, 2))
    reversal = await reverse_journal(db, tenant.id, entry.id, "Correction", uuid.uuid4())
    await db.flush()
    assert entry.posted and entry.reversed_by_id == reversal.id
    assert all(Decimal(row["balance"]) == 0 for row in await trial_balance(db, tenant.id))
    with pytest.raises(ValueError):
        await reverse_journal(db, tenant.id, entry.id, "Again", uuid.uuid4())


@pytest.mark.asyncio
async def test_payable_creation_posts_gl_and_settlement_cannot_duplicate(ledger):
    db, tenant, _, accounts, _, supplier, _ = ledger
    doc = await create_payable(
        db,
        tenant.id,
        {
            "supplier_id": supplier.id,
            "customer_id": None,
            "reference": "INV-001",
            "description": "Consulting",
            "amount": "100.00",
            "offset_account_id": accounts["5100"].id,
            "entry_date": date(2026, 1, 3),
        },
        uuid.uuid4(),
    )
    await db.flush()
    assert doc.source_journal_entry_id
    payload = {
        "amount": "30.00",
        "settled_on": date(2026, 1, 4),
        "payment_account_id": accounts["1000"].id,
        "reference": "BANK-1",
    }
    await settle_payable(db, tenant.id, doc.id, payload, uuid.uuid4())
    await db.flush()
    assert doc.paid_amount == Decimal("30.00")
    with pytest.raises(ValueError, match="already"):
        await settle_payable(db, tenant.id, doc.id, payload, uuid.uuid4())
    with pytest.raises(ValueError, match="exceeds"):
        await settle_payable(
            db,
            tenant.id,
            doc.id,
            {**payload, "reference": "BANK-2", "amount": "71.00"},
            uuid.uuid4(),
        )
    with pytest.raises(ValueError, match="asset account"):
        await settle_payable(
            db,
            tenant.id,
            doc.id,
            {**payload, "reference": "BANK-2", "payment_account_id": accounts["1200"].id},
            uuid.uuid4(),
        )


@pytest.mark.asyncio
async def test_cross_tenant_contacts_and_accounts_are_rejected(ledger):
    db, tenant, other, accounts, _, supplier, _ = ledger
    with pytest.raises(ValueError, match="workspace"):
        await create_payable(db, other.id, {"supplier_id": supplier.id}, uuid.uuid4())
    with pytest.raises(ValueError, match="workspace"):
        await general_ledger(db, other.id, accounts["1000"].id)
    assert await trial_balance(db, other.id) == []


@pytest.mark.asyncio
async def test_receivable_creation_has_matching_gl(ledger):
    db, tenant, _, accounts, _, _, customer = ledger
    doc = await create_receivable(
        db,
        tenant.id,
        {
            "customer_id": customer.id,
            "supplier_id": None,
            "reference": "INV-002",
            "description": "Services",
            "amount": "50",
            "offset_account_id": accounts["4000"].id,
            "entry_date": date(2026, 1, 3),
        },
        uuid.uuid4(),
    )
    await db.flush()
    assert doc.source_journal_entry_id
    ar = next(row for row in await trial_balance(db, tenant.id) if row["code"] == "1100")
    assert Decimal(ar["debit"]) == 50


@pytest.mark.asyncio
async def test_bank_match_is_exact_unique_and_reconciliation_checks_total(ledger):
    db, tenant, _, accounts, *_ = ledger
    entry = await posted(db, tenant, accounts, "1000", "4000", "10", date(2026, 1, 3))
    statement = BankStatement(
        tenant_id=tenant.id,
        account_id=accounts["1000"].id,
        statement_date=date(2026, 1, 31),
        opening_balance=0,
        closing_balance=20,
    )
    db.add(statement)
    await db.flush()
    first = BankStatementLine(
        statement_id=statement.id,
        transaction_date=date(2026, 1, 3),
        reference="A",
        description="One",
        amount=10,
    )
    second = BankStatementLine(
        statement_id=statement.id,
        transaction_date=date(2026, 1, 3),
        reference="B",
        description="Two",
        amount=10,
    )
    db.add_all([first, second])
    await db.flush()
    result = await auto_match(db, tenant.id, statement.id, uuid.uuid4())
    assert result["matched"] == 1 and result["unmatched"] == 1
    await db.flush()
    unmatched = first if first.matched_journal_id is None else second
    with pytest.raises(ValueError, match="already matched"):
        await confirm_match(db, tenant.id, statement.id, unmatched.id, entry.id, uuid.uuid4())
    with pytest.raises(ValueError, match="every"):
        await reconcile_statement(db, tenant.id, statement.id)


@pytest.mark.asyncio
async def test_invalid_account_type_and_report_dates_are_rejected(ledger):
    db, tenant, *_ = ledger
    with pytest.raises(ValueError, match="type"):
        await create_account(
            db, tenant.id, {"code": "9999", "name": "Mystery", "account_type": "invalid"}
        )
    with pytest.raises(ValueError, match="from_date"):
        await trial_balance(db, tenant.id, date(2026, 2, 1), date(2026, 1, 1))


@pytest.mark.asyncio
async def test_bank_reconciliation_rejects_one_cent_difference_and_locks_finalized_statement(
    ledger,
):
    db, tenant, _, accounts, *_ = ledger
    entry = await posted(db, tenant, accounts, "1000", "4000", "10", date(2026, 1, 3))
    statement = BankStatement(
        tenant_id=tenant.id,
        account_id=accounts["1000"].id,
        statement_date=date(2026, 1, 31),
        opening_balance=0,
        closing_balance=Decimal("10.01"),
    )
    db.add(statement)
    await db.flush()
    line = BankStatementLine(
        statement_id=statement.id,
        transaction_date=date(2026, 1, 3),
        reference="EXACT",
        description="Exact payment",
        amount=Decimal("10.01"),
    )
    db.add(line)
    await db.flush()
    with pytest.raises(ValueError, match="exactly"):
        await confirm_match(db, tenant.id, statement.id, line.id, entry.id, uuid.uuid4())
    line.amount = Decimal("10.00")
    await db.flush()
    await confirm_match(db, tenant.id, statement.id, line.id, entry.id, uuid.uuid4())
    await db.flush()
    with pytest.raises(ValueError, match="closing balance"):
        await reconcile_statement(db, tenant.id, statement.id)
    statement.closing_balance = Decimal("10.00")
    await db.flush()
    assert (await reconcile_statement(db, tenant.id, statement.id)).status == "reconciled"
    await db.flush()
    with pytest.raises(ValueError, match="open"):
        await auto_match(db, tenant.id, statement.id, uuid.uuid4())


@pytest.mark.asyncio
async def test_reversal_of_closed_period_posts_in_new_open_period_without_altering_history(ledger):
    from app.services.accounting import create_fiscal_period

    db, tenant, _, accounts, period, *_ = ledger
    entry = await posted(db, tenant, accounts, "1000", "4000", "10", date(2026, 1, 2))
    await close_fiscal_period(db, tenant.id, period.id, uuid.uuid4())
    await db.flush()
    next_period = await create_fiscal_period(
        db,
        tenant.id,
        {"name": "2027", "starts_on": date(2027, 1, 1), "ends_on": date(2027, 12, 31)},
    )
    reversal = await reverse_journal(
        db, tenant.id, entry.id, "Prior-period correction", uuid.uuid4(), date(2027, 1, 2)
    )
    await db.flush()
    assert reversal.period_id == next_period.id and entry.entry_date == date(2026, 1, 2)
    old = await financial_statements(db, tenant.id, to_date=date(2026, 12, 31))
    assert Decimal(old["profit_and_loss"]["net_profit"]) == 10
    assert all(Decimal(row["balance"]) == 0 for row in await trial_balance(db, tenant.id))


@pytest.mark.asyncio
async def test_rejected_journal_does_not_block_close_or_enter_reports(ledger):
    db, tenant, _, accounts, period, *_ = ledger
    entry = await post_journal(
        db,
        tenant.id,
        {
            "description": "Rejected adjustment",
            "entry_date": date(2026, 1, 2),
            "lines": [
                {"account_id": accounts["1000"].id, "debit": "10"},
                {"account_id": accounts["3000"].id, "credit": "10"},
            ],
        },
        uuid.uuid4(),
    )
    entry.approval_status = "rejected"
    await db.flush()
    assert await trial_balance(db, tenant.id) == []
    assert (await close_fiscal_period(db, tenant.id, period.id, uuid.uuid4())).status == "closed"


@pytest.mark.asyncio
async def test_accounting_reports_workspace_matches_ledger_workspace(ledger):
    from app.services.reports import accounting_report

    db, tenant, _, accounts, *_ = ledger
    await posted(db, tenant, accounts, "1000", "4000", "50", date(2026, 1, 3))
    await posted(db, tenant, accounts, "5100", "1000", "20", date(2026, 2, 3))
    fs = await financial_statements(db, tenant.id, date(2026, 2, 1), date(2026, 2, 28))
    report = await accounting_report(db, tenant.id, date(2026, 2, 1), date(2026, 2, 28))
    assert report["profit_and_loss"]["net_profit"] == fs["profit_and_loss"]["net_profit"]
    assert report["balance_sheet"]["assets"] == fs["balance_sheet"]["total_assets"]
    assert report["balance_sheet"]["equity"] == fs["balance_sheet"]["total_equity"]
    assert report["balance_sheet"]["balanced"] and report["cash_flow"]["net_operating"] is None


@pytest.mark.asyncio
async def test_reserved_account_cannot_be_created_with_wrong_type(ledger):
    db, tenant, *_ = ledger
    with pytest.raises(ValueError, match="reserved"):
        await create_account(
            db, tenant.id, {"code": "1100", "name": "Wrong AR", "account_type": "income"}
        )


@pytest.mark.asyncio
async def test_control_report_detects_unlinked_subledger_and_unbalanced_journal(ledger):
    from app.models.accounting import Payable
    from app.services.accounting_reports import ledger_controls

    db, tenant, _, accounts, _, supplier, _ = ledger
    doc = Payable(
        tenant_id=tenant.id,
        supplier_id=supplier.id,
        reference="Legacy",
        description="Unlinked bill",
        amount=Decimal("20"),
        paid_amount=0,
    )
    entry = JournalEntry(
        tenant_id=tenant.id,
        reference_type="legacy",
        reference_id=uuid.uuid4(),
        description="Empty legacy entry",
        entry_date=date(2026, 1, 2),
    )
    db.add_all([doc, entry])
    await db.flush()
    report = await ledger_controls(db, tenant.id)
    assert report["unlinked_open_documents"] == 1 and report["unbalanced_posted_journals"] == 1
    ap = next(r for r in report["reconciliations"] if r["account_code"] == "2000")
    assert Decimal(ap["difference"]) == -20


@pytest.mark.asyncio
async def test_taxed_expenses_cannot_debit_paye_control(ledger):
    from app.services.store import create_expense

    db, tenant, *_ = ledger
    with pytest.raises(ValueError, match="input-tax"):
        await create_expense(db, tenant.id, {"tax_amount": "7.50"}, "test")
    assert await trial_balance(db, tenant.id) == []


@pytest.mark.asyncio
async def test_expense_payment_uses_selected_settlement_account_and_exact_cents(ledger):
    from app.services.store import create_expense

    db, tenant, *_ = ledger
    await create_expense(
        db,
        tenant.id,
        {
            "category": "Services",
            "description": "Bank paid expense",
            "amount": "10.25",
            "tax_amount": "0",
            "payment_method": "bank_transfer",
        },
        str(uuid.uuid4()),
    )
    await db.flush()
    rows = await trial_balance(db, tenant.id)
    assert next(r for r in rows if r["code"] == "1020")["credit"] == "10.25"
    assert not any(r["code"] == "1000" for r in rows)
    with pytest.raises(ValueError, match="two decimal"):
        await create_expense(db, tenant.id, {"amount": "0.005"}, str(uuid.uuid4()))


@pytest.mark.asyncio
async def test_reversal_endpoint_requires_approval_permission_before_mutation(monkeypatch, ledger):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.api import accounting as routes
    from app.schemas.accounting import JournalReversalCreate

    db, tenant, *_ = ledger
    checked = []

    async def authorize(_db, _actor, permission):
        checked.append(permission)
        if permission == "accounting.approve":
            raise HTTPException(403, "not authorised")

    monkeypatch.setattr(routes, "authorize", authorize)
    with pytest.raises(HTTPException) as result:
        await routes.reverse(
            uuid.uuid4(),
            JournalReversalCreate(reason="Correction"),
            SimpleNamespace(tenant_id=tenant.id, user_id=uuid.uuid4()),
            db,
        )
    assert result.value.status_code == 403
    assert checked == ["accounting.post", "accounting.approve"]


@pytest.mark.asyncio
async def test_budget_income_variance_uses_credit_normal_sign(monkeypatch, ledger):
    from types import SimpleNamespace

    from app.api import accounting as routes
    from app.models.accounting import Budget, BudgetLine

    db, tenant, _, accounts, *_ = ledger
    await posted(db, tenant, accounts, "1000", "4000", "80", date(2026, 1, 3))
    budget = Budget(
        tenant_id=tenant.id,
        name="Income target",
        starts_on=date(2026, 1, 1),
        ends_on=date(2026, 1, 31),
    )
    db.add(budget)
    await db.flush()
    db.add(BudgetLine(budget_id=budget.id, account_id=accounts["4000"].id, amount=100))
    await db.flush()

    async def authorize(*_args):
        return None

    monkeypatch.setattr(routes, "authorize", authorize)
    result = await routes.budget_variance(budget.id, SimpleNamespace(tenant_id=tenant.id), db)
    assert Decimal(result["lines"][0]["actual"]) == 80
    assert Decimal(result["lines"][0]["variance"]) == 20


def test_accountant_role_can_read_financial_reports():
    """H6 remediation: the default accountant holds reports.read alongside
    accounting.read, so trial balance and financial statements are readable
    by the finance role and not only by operations managers."""
    from app.core.authorization import DEFAULT_ROLE_PERMISSIONS

    assert "reports.read" in DEFAULT_ROLE_PERMISSIONS["accountant"]
    assert "accounting.read" in DEFAULT_ROLE_PERMISSIONS["accountant"]
    assert "accounting.post" in DEFAULT_ROLE_PERMISSIONS["accountant"]


@pytest.mark.asyncio
async def test_budget_approval_requires_the_approve_capability(monkeypatch, ledger):
    """M9 remediation: budget approval is a distinct capability from drafting."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.api import accounting as routes
    from app.models.accounting import Budget, BudgetLine

    db, tenant, _, accounts, *_ = ledger
    budget = Budget(tenant_id=tenant.id, name="Draft budget",
                    starts_on=date(2026, 1, 1), ends_on=date(2026, 12, 31))
    db.add(budget)
    await db.flush()
    db.add(BudgetLine(budget_id=budget.id, account_id=accounts["5100"].id, amount=100))
    await db.flush()
    actor = SimpleNamespace(tenant_id=tenant.id, user_id=uuid.uuid4())
    checked = []

    async def authorize(_db, _actor, permission):
        checked.append(permission)
        if permission == "accounting.approve":
            raise HTTPException(403, "not authorised")

    monkeypatch.setattr(routes, "authorize", authorize)
    with pytest.raises(HTTPException) as result:
        await routes.approve_budget(budget.id, actor, db)
    assert result.value.status_code == 403
    assert checked == ["accounting.approve"]

    async def allow(_db, _actor, _permission):
        return None

    monkeypatch.setattr(routes, "authorize", allow)
    response = await routes.approve_budget(budget.id, actor, db)
    assert response["status"] == "approved"


@pytest.mark.asyncio
async def test_accounts_can_be_deactivated_and_reactivated_but_not_control_accounts(
    monkeypatch, ledger,
):
    """M11 remediation: a mistyped account can be retired from the workspace."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.api import accounting as routes
    from app.models.audit import AuditEvent

    db, tenant, _, accounts, *_ = ledger
    record = await create_account(
        db, tenant.id, {"code": "6100", "name": "Typo account", "account_type": "expense"}
    )
    await db.flush()
    actor = SimpleNamespace(tenant_id=tenant.id, user_id=uuid.uuid4())

    async def authorize(_db, _actor, _permission):
        return None

    monkeypatch.setattr(routes, "authorize", authorize)
    result = await routes.deactivate_account(record.id, actor, db)
    assert result["active"] is False
    with pytest.raises(HTTPException) as repeat:
        await routes.deactivate_account(record.id, actor, db)
    assert repeat.value.status_code == 409
    reactivated = await routes.activate_account(record.id, actor, db)
    assert reactivated["active"] is True
    event = await db.scalar(select(AuditEvent).where(
        AuditEvent.action == "account.deactivated", AuditEvent.entity_id == str(record.id)))
    assert event is not None

    with pytest.raises(HTTPException) as control:
        await routes.deactivate_account(accounts["2000"].id, actor, db)
    assert control.value.status_code == 400
    with pytest.raises(HTTPException) as missing:
        await routes.deactivate_account(uuid.uuid4(), actor, db)
    assert missing.value.status_code == 404


def test_journal_line_account_id_is_indexed():
    """M12 remediation: the account join column carries an index."""
    from app.models.accounting import JournalLine

    assert JournalLine.__table__.columns["account_id"].index is True
