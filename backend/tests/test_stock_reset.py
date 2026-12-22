"""Platform stock reset: zeroing must preserve the full ledger trail."""
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.accounting import JournalEntry, JournalLine
from app.models.base import Base
from app.models.catalog import Product
from app.models.inventory import ProductBatch, StockBalance, StockMovement, StockReset
from app.models.organization import Branch, Tenant
from app.services.inventory import adjust_stock, reset_stock_to_zero


async def _setup(engine):
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return async_sessionmaker(engine, expire_on_commit=False)


async def _receive(db, tenant, branch, product, quantity, unit_cost, batch_number=None,
                   expiry=None):
    await adjust_stock(db, tenant.id, {
        "branch_id": str(branch.id), "product_id": str(product.id),
        "quantity": str(quantity), "movement_type": "receive",
        "batch_number": batch_number, "expiry_date": expiry, "unit_cost": str(unit_cost),
    }, "test-device")


@pytest.mark.asyncio
async def test_reset_zeroes_every_balance_and_keeps_the_trail():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Reset Tenant", slug=f"reset-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product_a = Product(tenant_id=tenant.id, sku="RST-A", name="Item A",
                            selling_price=Decimal("10.00"), cost_price=Decimal("4.00"))
        product_b = Product(tenant_id=tenant.id, sku="RST-B", name="Item B",
                            selling_price=Decimal("8.00"), cost_price=Decimal("2.50"))
        db.add_all([branch, product_a, product_b])
        await db.flush()
        await _receive(db, tenant, branch, product_a, "10", "4.00", batch_number="B1",
                       expiry="2030-01-01")
        await _receive(db, tenant, branch, product_b, "4", "2.50")

        result = await reset_stock_to_zero(db, tenant.id, {
            "reason": "Goods received note covered a delivery that never arrived",
        }, uuid.uuid4(), "platform-device")
        await db.commit()

        balances = (await db.scalars(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id))).all()
        assert balances and all(Decimal(b.quantity) == 0 for b in balances)
        assert result["products_affected"] == 2
        assert Decimal(result["total_value"]) == Decimal("50.00")  # 10*4 + 4*2.5

        # Ledger: one negative movement per allocation, referencing the reset.
        movements = (await db.scalars(select(StockMovement).where(
            StockMovement.tenant_id == tenant.id,
            StockMovement.reference_type == "stock_reset"))).all()
        assert movements and all(Decimal(m.quantity) < 0 for m in movements)
        assert {m.movement_type for m in movements} == {"stock_reset"}
        batch_movements = [m for m in movements if m.batch_number == "B1"]
        assert len(batch_movements) == 1 and Decimal(batch_movements[0].quantity) == Decimal("-10.000")
        # Batch itself is depleted, not deleted.
        batch = await db.scalar(select(ProductBatch).where(
            ProductBatch.tenant_id == tenant.id, ProductBatch.batch_number == "B1"))
        assert batch is not None and Decimal(batch.quantity) == 0

        # Reset document persisted with totals.
        reset = await db.get(StockReset, uuid.UUID(result["stock_reset_id"]))
        assert reset is not None
        assert reset.products_affected == 2 and Decimal(reset.total_value) == Decimal("50.00")

        # Accounting: the inventory value hits the ledger (Dr 5300 / Cr 1200).
        journal = await db.get(JournalEntry, uuid.UUID(result["journal_entry_id"]))
        lines = (await db.scalars(select(JournalLine).where(
            JournalLine.journal_entry_id == journal.id))).all()
        assert sum(Decimal(line.debit) for line in lines) == Decimal("50.00")
        assert sum(Decimal(line.credit) for line in lines) == Decimal("50.00")

        # Audit: umbrella event carries the complete before-state.
        from app.models.audit import AuditEvent
        events = (await db.scalars(select(AuditEvent).where(
            AuditEvent.tenant_id == tenant.id,
            AuditEvent.action == "platform.stock_zeroed"))).all()
        assert len(events) == 1
        before_stock = events[0].before_data["stock"]
        assert {item["sku"] for item in before_stock} == {"RST-A", "RST-B"}
        item_a = next(item for item in before_stock if item["sku"] == "RST-A")
        assert item_a["quantity"] == "10.000"
        assert item_a["batches"][0]["batch_number"] == "B1"
    await engine.dispose()


@pytest.mark.asyncio
async def test_reset_product_filter_touches_only_selected_products():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Filter Tenant", slug=f"filter-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        keep = Product(tenant_id=tenant.id, sku="KEEP-1", name="Keep me",
                       selling_price=Decimal("5.00"), cost_price=Decimal("1.00"))
        zero = Product(tenant_id=tenant.id, sku="ZERO-1", name="Zero me",
                       selling_price=Decimal("5.00"), cost_price=Decimal("3.00"))
        db.add_all([branch, keep, zero])
        await db.flush()
        await _receive(db, tenant, branch, keep, "7", "1.00")
        await _receive(db, tenant, branch, zero, "3", "3.00")

        result = await reset_stock_to_zero(db, tenant.id, {
            "reason": "remove phantom receipt for a single product",
            "product_ids": [str(zero.id)],
        }, uuid.uuid4(), "platform-device")
        await db.commit()

        kept = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.product_id == keep.id))
        zeroed = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.product_id == zero.id))
        assert Decimal(kept.quantity) == Decimal("7.000")
        assert Decimal(zeroed.quantity) == 0
        assert result["products_affected"] == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_reset_branch_scope_and_expired_batches():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Scope Tenant", slug=f"scope-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        lagos = Branch(tenant_id=tenant.id, name="Lagos", code="LOS")
        abuja = Branch(tenant_id=tenant.id, name="Abuja", code="ABV")
        product = Product(tenant_id=tenant.id, sku="SCOPE-1", name="Scope item",
                          selling_price=Decimal("5.00"), cost_price=Decimal("2.00"))
        db.add_all([lagos, abuja, product])
        await db.flush()
        await _receive(db, tenant, lagos, product, "6", "2.00", batch_number="EXP",
                       expiry="2020-01-01")
        await _receive(db, tenant, abuja, product, "9", "2.00")

        result = await reset_stock_to_zero(db, tenant.id, {
            "reason": "branch-scoped reset including expired stock",
            "branch_id": str(lagos.id),
        }, uuid.uuid4(), "platform-device")
        await db.commit()

        lagos_balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == lagos.id))
        abuja_balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == abuja.id))
        assert Decimal(lagos_balance.quantity) == 0
        assert Decimal(abuja_balance.quantity) == Decimal("9.000")
        assert result["products_affected"] == 1
        assert Decimal(result["total_value"]) == Decimal("12.00")


@pytest.mark.asyncio
async def test_reset_rejects_empty_scope_and_short_reason():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Guard Tenant", slug=f"guard-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="GUARD-1", name="Guard item",
                          selling_price=Decimal("5.00"), cost_price=Decimal("1.00"))
        db.add_all([branch, product])
        await db.flush()

        with pytest.raises(ValueError, match="reason"):
            await reset_stock_to_zero(db, tenant.id, {"reason": "no"}, uuid.uuid4(), "d")

        with pytest.raises(ValueError, match="no stock to reset"):
            await reset_stock_to_zero(db, tenant.id, {
                "reason": "nothing has been received yet",
            }, uuid.uuid4(), "d")
    await engine.dispose()


@pytest.mark.asyncio
async def test_zero_endpoint_requires_platform_super_admin():
    """The route exists and is gated: an anonymous/non-super caller gets 404."""
    from httpx import ASGITransport, AsyncClient

    from app.core.security import CurrentActor, current_actor
    from app.db.session import get_db
    from app.main import app

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Gate Tenant", slug=f"gate-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.commit()

        async def override_db():
            yield db

        actor = CurrentActor(
            user_id=uuid.uuid4(), tenant_id=tenant.id, role="staff",
            branch_ids=set(), attributes={}, membership_attributes={},
            platform_role=None, is_platform_super_admin=False,
            is_platform_administrator=False,
        )

        async def override_actor():
            return actor

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[current_actor] = override_actor
        try:
            # localhost is in ALLOWED_HOSTS; the middleware 400s other hosts.
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://localhost") as client:
                response = await client.post(
                    f"/api/v1/platform/tenants/{tenant.id}/stock/zero",
                    json={"reason": "not allowed for outsiders"},
                )
            assert response.status_code == 404
        finally:
            app.dependency_overrides.pop(get_db, None)
            app.dependency_overrides.pop(current_actor, None)
    await engine.dispose()
