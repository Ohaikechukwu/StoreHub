"""Loyalty expiry enforcement: earned points actually retire on schedule."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.models.accounting import FiscalPeriod
from app.models.base import Base
from app.models.catalog import Product
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.sales import CashPoint, CashSession
from app.models.store import Customer, LoyaltyProgram, LoyaltyTransaction
from app.models.user import User
from app.services.inventory import adjust_stock
from app.services.pos import create_sale
from app.services.store import expire_loyalty_points_once


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Loyalty Tenant", slug=f"lo-{uuid.uuid4().hex[:8]}")
        user = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                    full_name="Cashier")
        db.add_all([tenant, user])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-L", name="Loyalty item",
                          selling_price=Decimal("100.00"), cost_price=Decimal("40.00"),
                          pos_enabled=True)
        db.add_all([branch, product])
        db.add(LoyaltyProgram(tenant_id=tenant.id, active=True,
                              points_per_currency=Decimal("1"),          # 1 point per ₦1
                              redemption_value_per_point=Decimal("0.50"),
                              minimum_redemption_points=10, expiry_days=30))
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "100", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "40.00",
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


@pytest.mark.asyncio
async def test_expired_points_are_retired_and_idempotent(workspace):
    db, tenant, user, branch, product, session = workspace
    customer = Customer(tenant_id=tenant.id, customer_number="CUS-LOY", name="Loyal Buyer")
    db.add(customer)
    await db.commit()
    # A sale earns 300 points (₦300 × 1), stamped to expire in 30 days.
    await create_sale(db, tenant.id, {
        "branch_id": str(branch.id), "cash_session_id": str(session.id),
        "sold_by_user_id": str(user.id), "customer_id": str(customer.id),
        "lines": [{"product_id": str(product.id), "quantity": "3", "unit_price": "100.00"}],
        "payments": [{"method": "cash", "amount": "300.00"}],
    }, "test-device")
    earn = (await db.scalars(select(LoyaltyTransaction).where(
        LoyaltyTransaction.transaction_type == "earn"))).one()
    assert Decimal(earn.points) == Decimal("300.000")

    # Time-travel the stamp into the past (the worker only sees dates).
    earn.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    await db.commit()

    first = await expire_loyalty_points_once(db, tenant.id)
    assert first["accounts"] == 1
    assert Decimal(first["expired_points"]) == Decimal("300.000")
    balance = await db.scalar(select(LoyaltyTransaction.points).where(
        LoyaltyTransaction.transaction_type == "expire"))
    assert Decimal(balance) == Decimal("-300.000")

    # A second pass must be a no-op: already-expired points are not re-expired.
    second = await expire_loyalty_points_once(db, tenant.id)
    assert second["accounts"] == 0


@pytest.mark.asyncio
async def test_expiry_never_drives_a_balance_negative(workspace):
    db, tenant, user, branch, product, session = workspace
    customer = Customer(tenant_id=tenant.id, customer_number="CUS-SPENT", name="Spender")
    db.add(customer)
    await db.commit()
    await create_sale(db, tenant.id, {
        "branch_id": str(branch.id), "cash_session_id": str(session.id),
        "sold_by_user_id": str(user.id), "customer_id": str(customer.id),
        "lines": [{"product_id": str(product.id), "quantity": "3", "unit_price": "100.00"}],
        "payments": [{"method": "cash", "amount": "300.00"}],
    }, "test-device")
    earn = (await db.scalars(select(LoyaltyTransaction).where(
        LoyaltyTransaction.transaction_type == "earn"))).one()
    earn.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
    # The customer already redeemed all 300 points on another purchase.
    redeem = LoyaltyTransaction(tenant_id=tenant.id, customer_id=customer.id,
                                account_id=earn.account_id, transaction_type="redeem",
                                points=Decimal("-300.000"), note="Spent on a later sale")
    db.add(redeem)
    from app.models.store import CustomerLoyaltyAccount
    account = await db.get(CustomerLoyaltyAccount, earn.account_id)
    account.points_balance = Decimal("0")
    await db.commit()

    result = await expire_loyalty_points_once(db, tenant.id)
    assert result["accounts"] == 0  # nothing left to expire
