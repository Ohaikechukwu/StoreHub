"""POS refund accounting: VAT/discount allocation and credit-tender routing.

Covers the 2026-09-12 H1/H2 remediation: refunds return what the customer
actually paid (proportional discount share plus VAT), the sale completes to
`refunded` exactly, and refunds of credit-tendered sales relieve the open
receivable instead of paying cash twice.
"""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.base import Base
from app.models.catalog import Product
from app.models.organization import Branch, Tenant
from app.models.sales import CashPoint, CashSession, Sale, SaleReturn
from app.models.store import Customer
from app.models.user import User
from app.services.inventory import adjust_stock
from app.services.pos import create_sale, refund_sale, void_sale_return


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def sale_fixture(db, *, unit_price="10.00", quantity="3", discount="0",
                       tax_rate=None, payments=None):
    tenant = Tenant(name="Refund Tenant", slug=f"refund-{uuid.uuid4().hex[:8]}")
    user = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                full_name="Cashier")
    db.add_all([tenant, user])
    await db.flush()
    from app.models.organization import TenantSettings
    db.add(TenantSettings(tenant_id=tenant.id,
                          enabled_modules=["store", "inventory", "stock", "accounting"]))
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    product = Product(tenant_id=tenant.id, sku="SKU-1", name="Test item",
                      selling_price=Decimal(unit_price), cost_price=Decimal("5.00"),
                      pos_enabled=True)
    db.add_all([branch, product])
    await db.flush()
    customer = None
    if (payments or [{"method": "cash"}])[0]["method"] == "credit":
        customer = Customer(tenant_id=tenant.id, customer_number=f"CUS-{uuid.uuid4().hex[:6]}",
                            name="Credit customer")
        db.add(customer)
        await db.flush()
    cash_point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=1)
    db.add(cash_point)
    await db.flush()
    await adjust_stock(db, tenant.id, {
        "branch_id": str(branch.id), "product_id": str(product.id),
        "quantity": "50", "movement_type": "receive", "batch_number": "B-1",
        "expiry_date": "2030-01-01", "unit_cost": "5.00",
    }, "test-device")
    cash_session = CashSession(tenant_id=tenant.id, branch_id=branch.id,
                               cash_point_id=cash_point.id, operator_id=user.id,
                               session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
    db.add(cash_session)
    await db.flush()
    payload = {
        "branch_id": str(branch.id), "cash_session_id": str(cash_session.id),
        "sold_by_user_id": str(user.id),
        "lines": [{"product_id": str(product.id), "quantity": quantity,
                   "unit_price": unit_price}],
        "payments": payments,
        "discount": discount,
    }
    if payload["payments"] is None:
        # Mirror the service's total: taxable = lines - discount, VAT on top.
        taxable = ((Decimal(unit_price) * Decimal(quantity)) - Decimal(discount)).quantize(
            Decimal("0.01"))
        total = taxable if not tax_rate else (
            taxable + (taxable * Decimal(tax_rate) / 100).quantize(Decimal("0.01")))
        payload["payments"] = [{"method": "cash", "amount": str(total)}]
    if tax_rate:
        # M8: charging tax requires the rate to be approved in the register.
        from app.models.store import TaxRate
        db.add(TaxRate(tenant_id=tenant.id, name="VAT", rate=Decimal(tax_rate), active=True))
        await db.flush()
        payload["tax_rate"] = tax_rate
    if Decimal(discount):
        payload["discount_reason"] = "Test discount"
    if customer:
        payload["customer_id"] = str(customer.id)
    result = await create_sale(db, tenant.id, payload, "test-device")
    sale = await db.get(Sale, uuid.UUID(result["sale_id"]))
    return tenant, user, branch, product, cash_session, sale


async def journal_for(db, reference_id):
    entry = await db.scalar(select(JournalEntry).where(
        JournalEntry.reference_type == "sale_return", JournalEntry.reference_id == reference_id))
    lines = (await db.scalars(select(JournalLine).where(
        JournalLine.journal_entry_id == entry.id))).all()
    accounts = {account.id: account for account in (await db.scalars(
        select(Account).where(Account.tenant_id == entry.tenant_id))).all()}
    return entry, [(accounts[line.account_id].code, line) for line in lines]


def line_for(lines, code):
    return next(line for line_code, line in lines if line_code == code)


@pytest.mark.asyncio
async def test_taxed_discounted_full_refund_returns_vat_and_exactly_the_amount_paid():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(
            db, discount="5.00", tax_rate="5")
        assert Decimal(sale.total) == Decimal("26.25")  # (30 - 5) + 5% = 26.25
        result = await refund_sale(db, tenant.id, sale.id, {
            "reason": "Customer returned everything",
            "lines": [{"product_id": str(product.id), "quantity": "3"}],
            "refund_method": "cash", "item_condition": "resellable",
            "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
        }, "test-device")
        await db.commit()

        assert Decimal(result["total"]) == Decimal("26.25")
        returned = await db.get(SaleReturn, uuid.UUID(result["sale_return_id"]))
        assert returned.total == Decimal("26.25")
        _, lines = await journal_for(db, returned.id)
        assert (line_for(lines, "4000").debit, line_for(lines, "4000").credit) == (
            Decimal("25.00"), Decimal("0.00"))
        assert (line_for(lines, "2205").debit, line_for(lines, "2205").credit) == (
            Decimal("1.25"), Decimal("0.00"))
        assert (line_for(lines, "1000").debit, line_for(lines, "1000").credit) == (
            Decimal("0.00"), Decimal("26.25"))
        sale = await db.get(Sale, sale.id)
        assert sale.status == "refunded"
    await engine.dispose()


@pytest.mark.asyncio
async def test_repeated_partial_returns_settle_to_exactly_the_amount_paid():
    # 3 x 3.33 = 9.99 at 5%: tax rounds to 0.50, so each single-unit refund
    # computes 3.50 and the final return must absorb the 1-cent residual.
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(
            db, unit_price="3.33", tax_rate="5")
        assert Decimal(sale.total) == Decimal("10.49")
        totals = []
        for _ in range(3):
            result = await refund_sale(db, tenant.id, sale.id, {
                "reason": "Partial return",
                "lines": [{"product_id": str(product.id), "quantity": "1"}],
                "refund_method": "cash", "item_condition": "damaged",
                "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
            }, "test-device")
            await db.commit()
            totals.append(Decimal(result["total"]))
        assert sum(totals) == Decimal(sale.total) == Decimal("10.49")
        assert totals[2] == Decimal("3.49")  # residual folded into the final return
        sale = await db.get(Sale, sale.id)
        assert sale.status == "refunded"
    await engine.dispose()


@pytest.mark.asyncio
async def test_credit_note_refund_and_its_void_relieve_then_restore_the_receivable():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(
            db, quantity="2", payments=[{"method": "credit", "amount": "20.00"}])
        receivable = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "1100"))
        result = await refund_sale(db, tenant.id, sale.id, {
            "reason": "Returned one unit",
            "lines": [{"product_id": str(product.id), "quantity": "1"}],
            "refund_method": "credit_note", "item_condition": "resellable",
        }, "test-device")
        await db.commit()
        assert Decimal(result["total"]) == Decimal("10.00")
        _, lines = await journal_for(db, uuid.UUID(result["sale_return_id"]))
        assert (line_for(lines, "1100").debit, line_for(lines, "1100").credit) == (
            Decimal("0.00"), Decimal("10.00"))
        assert not any(code == "1000" for code, _ in lines)

        void = await void_sale_return(db, tenant.id, uuid.UUID(result["sale_return_id"]),
                                      "Return entered in error", "test-device")
        await db.commit()
        void_lines = (await db.scalars(select(JournalLine).where(
            JournalLine.journal_entry_id == uuid.UUID(void["journal_entry_id"])))).all()
        accounts = {account.id: account.code for account in (await db.scalars(
            select(Account).where(Account.tenant_id == tenant.id))).all()}
        by_code = {accounts[line.account_id]: line for line in void_lines}
        assert (by_code["1100"].debit, by_code["1100"].credit) == (Decimal("10.00"), Decimal("0.00"))
        assert (by_code["4000"].debit, by_code["4000"].credit) == (Decimal("0.00"), Decimal("10.00"))
        sale = await db.get(Sale, sale.id)
        assert sale.status == "posted"
    await engine.dispose()


@pytest.mark.asyncio
async def test_cash_refund_of_a_credit_sale_is_rejected():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(
            db, payments=[{"method": "credit", "amount": "30.00"}])
        with pytest.raises(ValueError, match="remaining credit balance"):
            await refund_sale(db, tenant.id, sale.id, {
                "reason": "Cash on a credit sale",
                "lines": [{"product_id": str(product.id), "quantity": "1"}],
                "refund_method": "cash", "item_condition": "resellable",
                "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
            }, "test-device")
    await engine.dispose()


@pytest.mark.asyncio
async def test_full_credit_note_refund_voids_the_credit_sale_document():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(
            db, payments=[{"method": "credit", "amount": "30.00"}])
        await refund_sale(db, tenant.id, sale.id, {
            "reason": "Returned everything",
            "lines": [{"product_id": str(product.id), "quantity": "3"}],
            "refund_method": "credit_note", "item_condition": "resellable",
        }, "test-device")
        await db.commit()
        from app.models.accounting import Receivable
        receivable = (await db.scalars(select(Receivable).where(
            Receivable.tenant_id == tenant.id, Receivable.source_id == sale.id))).one()
        assert Decimal(receivable.amount) == Decimal("0.00")
        assert receivable.status == "voided"
        sale = await db.get(Sale, sale.id)
        assert sale.status == "refunded"
    await engine.dispose()


@pytest.mark.asyncio
async def test_mixed_payment_refund_uses_cash_first_then_the_receivable():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(db, payments=[
            {"method": "credit", "amount": "10.00"},
            {"method": "cash", "amount": "20.00"},
        ])
        first = await refund_sale(db, tenant.id, sale.id, {
            "reason": "One unit back",
            "lines": [{"product_id": str(product.id), "quantity": "1"}],
            "refund_method": "cash", "item_condition": "resellable",
            "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
        }, "test-device")
        await db.commit()
        _, lines = await journal_for(db, uuid.UUID(first["sale_return_id"]))
        assert line_for(lines, "1000").credit == Decimal("10.00")
        assert not any(code == "1100" for code, _ in lines)

        second = await refund_sale(db, tenant.id, sale.id, {
            "reason": "Second unit back",
            "lines": [{"product_id": str(product.id), "quantity": "1"}],
            "refund_method": "cash", "item_condition": "resellable",
            "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
        }, "test-device")
        await db.commit()
        _, lines = await journal_for(db, uuid.UUID(second["sale_return_id"]))
        assert line_for(lines, "1000").credit == Decimal("10.00")

        third = await refund_sale(db, tenant.id, sale.id, {
            "reason": "Final unit back",
            "lines": [{"product_id": str(product.id), "quantity": "1"}],
            "refund_method": "credit_note", "item_condition": "resellable",
        }, "test-device")
        await db.commit()
        # The paid (cash) portion is exhausted, so the last unit refunds
        # against the receivable instead of paying the customer twice.
        _, lines = await journal_for(db, uuid.UUID(third["sale_return_id"]))
        assert not any(code == "1000" for code, _ in lines)
        assert line_for(lines, "1100").credit == Decimal("10.00")
        from app.models.accounting import Receivable
        receivable = (await db.scalars(select(Receivable).where(
            Receivable.tenant_id == tenant.id, Receivable.source_id == sale.id))).one()
        assert receivable.status == "voided"
        sale = await db.get(Sale, sale.id)
        assert sale.status == "refunded"
    await engine.dispose()


@pytest.mark.asyncio
async def test_prior_credit_note_refund_consumes_tender_capacity():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(db, quantity="2")
        first = await refund_sale(db, tenant.id, sale.id, {
            "reason": "Store credit preferred",
            "lines": [{"product_id": str(product.id), "quantity": "1"}],
            "refund_method": "credit_note", "item_condition": "resellable",
        }, "test-device")
        await db.commit()
        _, lines = await journal_for(db, uuid.UUID(first["sale_return_id"]))
        assert line_for(lines, "2200").credit == Decimal("10.00")

        second = await refund_sale(db, tenant.id, sale.id, {
            "reason": "Cash for the rest",
            "lines": [{"product_id": str(product.id), "quantity": "1"}],
            "refund_method": "cash", "item_condition": "resellable",
            "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
        }, "test-device")
        await db.commit()
        _, lines = await journal_for(db, uuid.UUID(second["sale_return_id"]))
        assert line_for(lines, "1000").credit == Decimal("10.00")
        assert not any(code == "2200" for code, _ in lines)
    await engine.dispose()


@pytest.mark.asyncio
async def test_fully_discounted_refund_posts_no_zero_amount_journal_lines():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(
            db, discount="30.00")
        assert Decimal(sale.total) == Decimal("0.00")
        result = await refund_sale(db, tenant.id, sale.id, {
            "reason": "Goods returned",
            "lines": [{"product_id": str(product.id), "quantity": "3"}],
            "refund_method": "cash", "item_condition": "resellable",
            "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
        }, "test-device")
        await db.commit()
        assert Decimal(result["total"]) == Decimal("0.00")
        _, lines = await journal_for(db, uuid.UUID(result["sale_return_id"]))
        # Only the COGS reversal may post: the one-sided journal-line check
        # forbids zero-value revenue/settlement lines.
        assert {(code, line.debit, line.credit) for code, line in lines} == {
            ("1200", Decimal("15.00"), Decimal("0.00")),
            ("5000", Decimal("0.00"), Decimal("15.00")),
        }
        sale = await db.get(Sale, sale.id)
        assert sale.status == "refunded"
    await engine.dispose()


@pytest.mark.asyncio
async def test_untaxed_refund_posts_no_vat_line_and_the_split_ignores_voided_returns():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(db, quantity="2")
        first = await refund_sale(db, tenant.id, sale.id, {
            "reason": "One back",
            "lines": [{"product_id": str(product.id), "quantity": "1"}],
            "refund_method": "cash", "item_condition": "resellable",
            "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
        }, "test-device")
        await db.commit()
        _, lines = await journal_for(db, uuid.UUID(first["sale_return_id"]))
        assert not any(code == "2205" for code, _ in lines)
        assert line_for(lines, "1000").credit == Decimal("10.00")

        await void_sale_return(db, tenant.id, uuid.UUID(first["sale_return_id"]),
                               "Entered in error", "test-device")
        await db.commit()
        from app.services.pos import _posted_refund_split
        assert await _posted_refund_split(db, tenant.id, [uuid.UUID(first["sale_return_id"])]) == (
            Decimal("0.00"), Decimal("0.00"))
    await engine.dispose()


@pytest.mark.asyncio
async def test_over_refund_is_still_rejected_after_the_allocation_change():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(db)
        with pytest.raises(ValueError, match="refund quantity exceeds sale quantity"):
            await refund_sale(db, tenant.id, sale.id, {
                "reason": "Too much",
                "lines": [{"product_id": str(product.id), "quantity": "4"}],
                "refund_method": "cash", "item_condition": "resellable",
                "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
            }, "test-device")
        assert not (await db.scalars(select(SaleReturn))).all()
    await engine.dispose()
