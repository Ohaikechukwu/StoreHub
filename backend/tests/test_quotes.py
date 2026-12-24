"""Quotes: creation math, lifecycle, and exactly-once conversion at the till."""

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
from app.models.inventory import StockBalance
from app.models.sales import CashPoint, CashSession, Quote
from app.models.store import Customer
from app.models.user import User
from app.services.inventory import adjust_stock
from app.services.pos import create_sale
from app.services.quotes import (create_quote, list_quotes, mark_quote_converted,
                                 quote_details, update_quote_status)


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Quote Tenant", slug=f"qt-{uuid.uuid4().hex[:8]}")
        user = User(email=f"staff-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                    full_name="Seller")
        db.add_all([tenant, user])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-Q", name="Quotable item",
                          selling_price=Decimal("50.00"), cost_price=Decimal("20.00"),
                          pos_enabled=True)
        customer = Customer(tenant_id=tenant.id, customer_number="CUS-QT", name="Quote Buyer")
        db.add_all([branch, product, customer])
        await db.flush()
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "30", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "20.00",
        }, "test-device")
        cash_point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=1)
        db.add(cash_point)
        await db.flush()
        session = CashSession(tenant_id=tenant.id, branch_id=branch.id,
                              cash_point_id=cash_point.id, operator_id=user.id,
                              session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
        db.add(session)
        await db.commit()
        yield db, tenant, user, branch, product, customer, session
        db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_quote_math_and_lifecycle(workspace):
    db, tenant, user, branch, product, customer, session = workspace
    result = await create_quote(db, tenant.id, {
        "branch_id": str(branch.id), "customer_id": str(customer.id),
        "valid_until": (date.today() + timedelta(days=7)).isoformat(),
        "tax_rate": "5",
        "discount": "10", "discount_reason": "Loyalty discount",
        "notes": "Valid one week",
        "lines": [{"product_id": str(product.id), "quantity": "4"}],
    }, user.id, "test-device")
    await db.commit()
    detail = await quote_details(db, tenant.id, result["quote_number"])
    assert detail["customer_name"] == "Quote Buyer"
    assert Decimal(detail["subtotal"]) == Decimal("200.00")
    assert Decimal(detail["total"]) == Decimal("199.50")  # (200 − 10) × 1.05
    assert detail["status"] == "draft"

    updated = await update_quote_status(db, tenant.id, uuid.UUID(result["quote_id"]),
                                        "sent", user.id, "test-device")
    assert updated["status"] == "sent"
    listed = await list_quotes(db, tenant.id, status="sent")
    assert len(listed) == 1 and listed[0]["quote_number"] == result["quote_number"]
    with pytest.raises(ValueError, match="sent, accepted, or declined"):
        await update_quote_status(db, tenant.id, uuid.UUID(result["quote_id"]),
                                  "converted", user.id, "test-device")


@pytest.mark.asyncio
async def test_conversion_posts_a_real_sale_exactly_once(workspace):
    db, tenant, user, branch, product, customer, session = workspace
    quote = await create_quote(db, tenant.id, {
        "branch_id": str(branch.id),
        "valid_until": (date.today() + timedelta(days=7)).isoformat(),
        "lines": [{"product_id": str(product.id), "quantity": "4"}],
    }, user.id, "test-device")
    detail = await quote_details(db, tenant.id, quote["quote_number"])
    line = detail["lines"][0]
    sale = await create_sale(db, tenant.id, {
        "branch_id": str(branch.id), "cash_session_id": str(session.id),
        "sold_by_user_id": str(user.id), "customer_id": str(customer.id),
        "quote_id": detail["id"],
        "lines": [{"product_id": line["product_id"], "quantity": line["quantity"],
                   "unit_price": line["unit_price"]}],
        "payments": [{"method": "cash", "amount": detail["total"]}],
    }, "test-device")
    await db.commit()
    stored_quote = await db.get(Quote, uuid.UUID(detail["id"]))
    assert stored_quote.status == "converted"
    assert str(stored_quote.converted_sale_id) == sale["sale_id"]
    balance = await db.scalar(select(StockBalance.quantity).where(
        StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
        StockBalance.product_id == product.id))
    assert Decimal(balance) == Decimal("26.00")  # 30 − 4

    with pytest.raises(ValueError, match="already converted"):
        await mark_quote_converted(db, tenant.id, uuid.UUID(detail["id"]),
                                   uuid.uuid4(), "test-device")


@pytest.mark.asyncio
async def test_expired_quotes_refuse_conversion_and_acceptance(workspace):
    db, tenant, user, branch, product, customer, session = workspace
    quote = await create_quote(db, tenant.id, {
        "branch_id": str(branch.id),
        "valid_until": (date.today() - timedelta(days=1)).isoformat(),
        "lines": [{"product_id": str(product.id), "quantity": "2"}],
    }, user.id, "test-device")
    detail = await quote_details(db, tenant.id, quote["quote_number"])
    assert detail["status"] == "expired"  # effective, though stored as draft

    with pytest.raises(ValueError, match="validity date"):
        await mark_quote_converted(db, tenant.id, uuid.UUID(detail["id"]),
                                   uuid.uuid4(), "test-device")
    with pytest.raises(ValueError, match="validity date"):
        await update_quote_status(db, tenant.id, uuid.UUID(detail["id"]),
                                  "accepted", user.id, "test-device")
