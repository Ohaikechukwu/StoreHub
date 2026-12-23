"""Promotion engine regressions: best-wins, windows, scopes, refunds."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.core.authorization import create_default_roles
from app.core.security import current_actor
from app.db.session import get_db
from app.models.accounting import FiscalPeriod
from app.models.base import Base
from app.models.catalog import Product
from app.models.organization import Branch, Tenant
from app.models.user import User
from app.models.sales import CashPoint, CashSession, SaleLine
from app.models.licensing import TenantModuleLicense
from app.models.organization import TenantSettings
from app.models.store import Promotion
from app.services.inventory import adjust_stock
from app.services.pos import create_sale, refund_sale
from app.services.promotions import evaluate_basket


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def workspace():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="Promo Tenant", slug=f"promo-{uuid.uuid4().hex[:8]}")
        user = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                    full_name="Cashier")
        db.add_all([tenant, user])
        await db.flush()
        branch_a = Branch(tenant_id=tenant.id, name="Branch A", code="A")
        branch_b = Branch(tenant_id=tenant.id, name="Branch B", code="B")
        product = Product(tenant_id=tenant.id, sku="SKU-P", name="Promo item", category="drinks",
                          selling_price=Decimal("10.00"), cost_price=Decimal("4.00"),
                          pos_enabled=True)
        db.add_all([branch_a, branch_b, product])
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch_a.id), "product_id": str(product.id),
            "quantity": "100", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "4.00",
        }, "test-device")
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch_b.id), "product_id": str(product.id),
            "quantity": "100", "movement_type": "receive", "batch_number": "B-2",
            "unit_cost": "4.00",
        }, "test-device")
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store", "inventory"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="inventory", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        cash_point = CashPoint(tenant_id=tenant.id, branch_id=branch_a.id, number=1)
        db.add(cash_point)
        await db.flush()
        session = CashSession(tenant_id=tenant.id, branch_id=branch_a.id,
                              cash_point_id=cash_point.id, operator_id=user.id,
                              session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
        db.add(session)
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        await db.flush()
        yield db, tenant, user, branch_a, branch_b, product, session
        db.rollback()
    await engine.dispose()


async def post_sale(db, tenant, branch, session, product, quantity="3", unit_price="10.00", **extra):
    """Build and post a sale whose tender matches the post-promotion total.

    Mirrors the real checkout: the POS client learns the promotion discount
    from the register before tendering, and the server recomputes it at post
    time as the source of truth.
    """
    lines = [{"product": product, "quantity": Decimal(quantity), "unit_price": Decimal(unit_price)}]
    promotion_discount, _ = await evaluate_basket(db, tenant.id, branch.id, lines)
    gross = Decimal(unit_price) * Decimal(quantity)
    total = gross - promotion_discount - Decimal(extra.get("discount") or 0)
    payload = {
        "branch_id": str(branch.id), "cash_session_id": str(session.id),
        "sold_by_user_id": str(session.operator_id),
        "lines": [{"product_id": str(product.id), "quantity": quantity, "unit_price": unit_price}],
        "payments": [{"method": "cash", "amount": str(total)}],
    }
    payload.update(extra)
    return await create_sale(db, tenant.id, payload, "test-device")


def running_promotion(tenant_id, **overrides):
    now = datetime.now(timezone.utc)
    fields = {
        "tenant_id": tenant_id, "name": "Test promo", "kind": "percent_off",
        "value": Decimal("20"), "scope_type": "product",
        "scope_values": [], "starts_at": now - timedelta(minutes=5),
        "ends_at": now + timedelta(hours=1), "active": True,
    }
    fields.update(overrides)
    return Promotion(**fields)


@pytest.mark.asyncio
async def test_best_promotion_wins_and_stamps_the_line(workspace):
    db, tenant, user, branch, _, product, session = workspace
    product_scope = [str(product.id)]
    db.add_all([
        running_promotion(tenant.id, name="Strong percent", kind="percent_off",
                          value=Decimal("20"), scope_values=product_scope),
        running_promotion(tenant.id, name="Weak flat", kind="amount_off",
                          value=Decimal("1.00"), scope_values=product_scope),
    ])
    await db.commit()
    result = await post_sale(db, tenant, branch, session, product)
    await db.commit()
    # 3 × 10.00 = 30.00 gross; 20% = 6.00 beats 3 × 1.00 = 3.00.
    assert Decimal(result["promotion_discount"]) == Decimal("6.00")
    assert Decimal(result["total"]) == Decimal("24.00")
    sale_line = (await db.scalars(select(SaleLine).where(
        SaleLine.sale_id == uuid.UUID(result["sale_id"])))).one()
    assert Decimal(sale_line.line_discount) == Decimal("6.00")
    assert sale_line.promotion_id is not None


@pytest.mark.asyncio
async def test_amount_off_is_capped_at_the_unit_price(workspace):
    db, tenant, user, branch, _, product, session = workspace
    db.add(running_promotion(tenant.id, name="Over-generous", kind="amount_off",
                             value=Decimal("15.00"), scope_values=[str(product.id)]))
    await db.commit()
    result = await post_sale(db, tenant, branch, session, product)
    await db.commit()
    # Cap: 3 × min(15, 10) = 30 discount on a 30 basket → free, zero total.
    assert Decimal(result["promotion_discount"]) == Decimal("30.00")
    assert Decimal(result["total"]) == Decimal("0.00")


@pytest.mark.asyncio
async def test_expired_inactive_and_future_promotions_do_not_apply(workspace):
    db, tenant, user, branch, _, product, session = workspace
    scope = [str(product.id)]
    now = datetime.now(timezone.utc)
    db.add_all([
        running_promotion(tenant.id, name="Expired", scope_values=scope,
                          starts_at=now - timedelta(hours=2), ends_at=now - timedelta(hours=1)),
        running_promotion(tenant.id, name="Not yet", scope_values=scope,
                          starts_at=now + timedelta(hours=1)),
        running_promotion(tenant.id, name="Disabled", scope_values=scope, active=False),
    ])
    await db.commit()
    result = await post_sale(db, tenant, branch, session, product)
    await db.commit()
    assert Decimal(result["promotion_discount"]) == Decimal("0.00")
    assert Decimal(result["total"]) == Decimal("30.00")


@pytest.mark.asyncio
async def test_category_and_branch_scoping(workspace):
    db, tenant, user, branch_a, branch_b, product, session = workspace
    db.add(running_promotion(tenant.id, name="Drinks category", kind="percent_off",
                             value=Decimal("10"), scope_type="category",
                             scope_values=["Drinks", "snacks"]))
    db.add(running_promotion(tenant.id, name="Branch B only", kind="percent_off",
                             value=Decimal("50"), scope_values=[str(product.id)],
                             branch_id=branch_b.id))
    await db.commit()
    # Category promo applies at branch A; the branch-B promo must not leak.
    result = await post_sale(db, tenant, branch_a, session, product)
    await db.commit()
    assert Decimal(result["promotion_discount"]) == Decimal("3.00")

    point_b = CashPoint(tenant_id=tenant.id, branch_id=branch_b.id, number=2)
    db.add(point_b)
    await db.flush()
    session_b = CashSession(tenant_id=tenant.id, branch_id=branch_b.id,
                            cash_point_id=point_b.id, operator_id=user.id,
                            session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
    db.add(session_b)
    await db.flush()
    result_b = await post_sale(db, tenant, branch_b, session_b, product)
    await db.commit()
    # At branch B both the category (10%) and branch (50%) promos are eligible;
    # best-wins picks 50%: 30.00 → 15.00 discount.
    assert Decimal(result_b["promotion_discount"]) == Decimal("15.00")


@pytest.mark.asyncio
async def test_promotion_discount_shares_the_manual_discount_budget(workspace):
    db, tenant, user, branch, _, product, session = workspace
    db.add(running_promotion(tenant.id, name="Quarter off", kind="percent_off",
                             value=Decimal("25"), scope_values=[str(product.id)]))
    await db.commit()
    result = await post_sale(db, tenant, branch, session, product,
                             discount="3.00", discount_reason="Regular customer")
    await db.commit()
    # subtotal 30 − promo 7.50 − manual 3.00 = 19.50.
    assert Decimal(result["promotion_discount"]) == Decimal("7.50")
    assert Decimal(result["total"]) == Decimal("19.50")


@pytest.mark.asyncio
async def test_refund_returns_the_net_promotional_price(workspace):
    db, tenant, user, branch, _, product, session = workspace
    db.add(running_promotion(tenant.id, name="Tenth off", kind="percent_off",
                             value=Decimal("10"), scope_values=[str(product.id)]))
    await db.commit()
    sale = await post_sale(db, tenant, branch, session, product)
    await db.commit()
    refund = await refund_sale(db, tenant.id, uuid.UUID(sale["sale_id"]), {
        "reason": "Changed mind",
        "lines": [{"product_id": str(product.id), "quantity": "3"}],
        "refund_method": "cash", "item_condition": "resellable",
        "cash_session_id": str(session.id), "refunded_by_user_id": str(user.id),
    }, "test-device")
    await db.commit()
    # The customer paid 27.00 after the 10% promotion; the refund matches it.
    assert Decimal(refund["total"]) == Decimal("27.00")


@pytest.mark.asyncio
async def test_promotion_register_api_permissions(workspace):
    from app.core.authorization import create_default_roles
    from app.models.user import TenantMembership

    db, tenant, user, branch, _, product, session = workspace
    roles = await create_default_roles(db, tenant.id)
    membership = TenantMembership(tenant_id=tenant.id, user_id=user.id,
                                  role="cashier", role_id=roles["cashier"].id, active=True)
    db.add(membership)
    await db.flush()
    promotion = running_promotion(tenant.id, scope_values=[str(product.id)])
    db.add(promotion)
    await db.commit()

    from app.core.security import load_active_actor
    actor = await load_active_actor(db, user.id, tenant.id)
    app = FastAPI()
    from app.api.promotions import router as promotions_router
    app.include_router(promotions_router)
    app.dependency_overrides[current_actor] = lambda: actor
    app.dependency_overrides[get_db] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/promotions", json={
            "name": "Cashier promo", "kind": "percent_off", "value": "5",
            "scope_type": "category", "scope_values": ["drinks"],
            "starts_at": datetime.now(timezone.utc).isoformat(),
        })
        assert created.status_code == 403  # cashier lacks promotions.manage
        # Cashiers may read the register (the till displays running promos).
        listed = await client.get("/promotions")
        assert listed.status_code == 200
        assert any(item["name"] == "Test promo" for item in listed.json())

    membership.role, membership.role_id = "owner", roles["owner"].id
    await db.commit()
    actor = await load_active_actor(db, user.id, tenant.id)
    app.dependency_overrides[current_actor] = lambda: actor
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/promotions", json={
            "name": "Owner promo", "kind": "percent_off", "value": "5",
            "scope_type": "product", "scope_values": [str(product.id)],
            "starts_at": datetime.now(timezone.utc).isoformat(),
        })
        assert created.status_code == 201, created.text
        updated = await client.put(f"/promotions/{created.json()['id']}", json={"active": False})
        assert updated.status_code == 200
        assert updated.json()["active"] is False
        invalid = await client.post("/promotions", json={
            "name": "Bad promo", "kind": "percent_off", "value": "150",
            "scope_type": "product", "scope_values": [str(product.id)],
            "starts_at": datetime.now(timezone.utc).isoformat(),
        })
        # Pydantic wraps the value-range validation as a 422.
        assert invalid.status_code == 422
