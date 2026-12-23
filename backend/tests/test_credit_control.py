"""Customer credit control: limits at the till and printable statements."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.models.accounting import FiscalPeriod, Receivable
from app.models.base import Base
from app.models.catalog import Product
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.sales import CashPoint, CashSession
from app.models.store import Customer
from app.models.user import User
from app.services.inventory import adjust_stock
from app.services.pos import create_sale, customer_statement, outstanding_credit, settle_pos_credit


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Credit Control", slug=f"cc-{uuid.uuid4().hex[:8]}")
        user = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                    full_name="Cashier")
        db.add_all([tenant, user])
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-C", name="Widget",
                          selling_price=Decimal("10.00"), cost_price=Decimal("4.00"),
                          pos_enabled=True)
        db.add_all([branch, product, TenantSettings(tenant_id=tenant.id, enabled_modules=["store"])])
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "100", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "4.00",
        }, "test-device")
        cash_point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=1)
        db.add(cash_point)
        await db.flush()
        session = CashSession(tenant_id=tenant.id, branch_id=branch.id,
                              cash_point_id=cash_point.id, operator_id=user.id,
                              session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
        db.add(session)
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        await db.flush()
        yield db, tenant, user, branch, product, session
        db.rollback()
    await engine.dispose()


async def credit_sale(db, tenant, branch, session, product, customer, amount="40.00",
                      extra_limit=None):
    # Whole units at ₦10: the quantity must tender exactly the credit amount.
    quantity = str(Decimal(amount) / Decimal("10.00"))
    if extra_limit is not None:
        customer.credit_limit = Decimal(extra_limit)
        await db.flush()
    return await create_sale(db, tenant.id, {
        "branch_id": str(branch.id), "cash_session_id": str(session.id),
        "sold_by_user_id": str(session.operator_id),
        "customer_id": str(customer.id),
        "lines": [{"product_id": str(product.id), "quantity": quantity, "unit_price": "10.00"}],
        "payments": [{"method": "credit", "amount": amount}],
    }, "test-device")


@pytest.mark.asyncio
async def test_credit_limit_blocks_a_sale_past_the_cap(workspace):
    db, tenant, user, branch, product, session = workspace
    customer = Customer(tenant_id=tenant.id, customer_number="CUS-LIMIT", name="Capped Buyer",
                        credit_limit=Decimal("50.00"))
    db.add(customer)
    await db.commit()
    await credit_sale(db, tenant, branch, session, product, customer, amount="30.00")
    assert await outstanding_credit(db, tenant.id, customer.id) == Decimal("30.00")
    with pytest.raises(ValueError, match="credit limit exceeded"):
        # 30 outstanding + 30 new = 60 > 50 cap.
        await credit_sale(db, tenant, branch, session, product, customer, amount="30.00")
    # Within the remaining headroom is fine.
    await credit_sale(db, tenant, branch, session, product, customer, amount="20.00")
    assert await outstanding_credit(db, tenant.id, customer.id) == Decimal("50.00")


@pytest.mark.asyncio
async def test_repayment_frees_credit_headroom(workspace):
    db, tenant, user, branch, product, session = workspace
    customer = Customer(tenant_id=tenant.id, customer_number="CUS-FREE", name="Repayer",
                        credit_limit=Decimal("40.00"))
    db.add(customer)
    await db.commit()
    await credit_sale(db, tenant, branch, session, product, customer, amount="40.00")
    with pytest.raises(ValueError, match="credit limit exceeded"):
        await credit_sale(db, tenant, branch, session, product, customer, amount="10.00")
    receivable = (await db.scalars(select(Receivable).where(
        Receivable.customer_id == customer.id))).one()
    await settle_pos_credit(db, tenant.id, {
        "receivable_id": str(receivable.id), "amount": "40.00", "method": "cash",
        "reference": "FULL-PAY",
    }, user.id, "test-device")
    await db.commit()
    assert await outstanding_credit(db, tenant.id, customer.id) == Decimal("0.00")
    # Full headroom again.
    await credit_sale(db, tenant, branch, session, product, customer, amount="40.00")


@pytest.mark.asyncio
async def test_no_limit_means_unlimited_and_walkin_can_be_capped(workspace):
    db, tenant, user, branch, product, session = workspace
    unlimited = Customer(tenant_id=tenant.id, customer_number="CUS-OPEN", name="Open Buyer")
    db.add(unlimited)
    await db.commit()
    for _ in range(3):
        await credit_sale(db, tenant, branch, session, product, unlimited, amount="30.00")
    assert await outstanding_credit(db, tenant.id, unlimited.id) == Decimal("90.00")

    # The walk-in bucket: no limit by default...
    from app.services.pos import unknown_customer
    bucket = await unknown_customer(db, tenant.id)
    assert bucket.credit_limit is None
    await create_sale(db, tenant.id, {
        "branch_id": str(branch.id), "cash_session_id": str(session.id),
        "sold_by_user_id": str(session.operator_id),
        "lines": [{"product_id": str(product.id), "quantity": "2", "unit_price": "10.00"}],
        "payments": [{"method": "credit", "amount": "20.00"}],
    }, "test-device")
    # ...but a company may cap anonymous credit as policy.
    bucket.credit_limit = Decimal("25.00")
    await db.commit()
    with pytest.raises(ValueError, match="Walk-in credit"):
        await create_sale(db, tenant.id, {
            "branch_id": str(branch.id), "cash_session_id": str(session.id),
            "sold_by_user_id": str(session.operator_id),
            "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "10.00"}],
            "payments": [{"method": "credit", "amount": "10.00"}],
        }, "test-device")


@pytest.mark.asyncio
async def test_statement_reconciles_charges_repayments_and_windows(workspace):
    db, tenant, user, branch, product, session = workspace
    customer = Customer(tenant_id=tenant.id, customer_number="CUS-STMT", name="Statement Buyer",
                        credit_limit=Decimal("100.00"))
    db.add(customer)
    await db.commit()
    first = await credit_sale(db, tenant, branch, session, product, customer,
                              amount="30.00")
    receivable = (await db.scalars(select(Receivable).where(
        Receivable.customer_id == customer.id))).one()
    await settle_pos_credit(db, tenant.id, {
        "receivable_id": str(receivable.id), "amount": "20.00", "method": "cash",
        "reference": "PART-PAY-1",
    }, user.id, "test-device")
    second = await credit_sale(db, tenant, branch, session, product, customer,
                               amount="10.00")
    await db.commit()

    full = await customer_statement(db, tenant.id, customer.id)
    assert full["customer"]["credit_limit"] == "100.00"
    assert full["totals"]["charges"] == "40.00"
    assert full["totals"]["payments"] == "20.00"
    assert full["totals"]["lifetime_balance"] == "20.00"
    assert full["outstanding_balance"] == "20.00"
    assert full["opening_balance"] == "0.00"
    assert len(full["rows"]) == 3  # two charges + one repayment

    # A window starting after every activity carries the net position into
    # the opening balance: both charges (40) minus the repayment (20).
    after_all = date.today() + timedelta(days=3)
    windowed = await customer_statement(db, tenant.id, customer.id, start=after_all)
    assert Decimal(windowed["opening_balance"]) == Decimal("20.00")
    assert windowed["rows"] == []
    assert windowed["closing_balance"] == "20.00"

    # Today's window includes everything and opens at zero.
    today = await customer_statement(db, tenant.id, customer.id, start=date.today())
    assert Decimal(today["opening_balance"]) == Decimal("0.00")
    assert len(today["rows"]) == 3
    assert today["closing_balance"] == "20.00"
