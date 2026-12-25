"""Stock upsert upload: the sheet builds the catalogue and one draft PO.

The core promise: an upload never touches stock or the ledger directly. It
creates missing products (unsellable until receipt) and a draft purchase order
that shows up in purchasing history; review, approve, and receive turn it into
ordinary GRN batches, activated prices, and an accounts-payable row.
"""
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.accounting import JournalEntry, JournalLine, Payable
from app.models.base import Base
from app.models.catalog import Product, ProductPriceHistory
from app.models.inventory import ProductBatch, StockBalance, StockMovement
from app.models.organization import Branch, Tenant
from app.models.purchasing import PurchaseOrder, PurchaseOrderLine, Supplier
from app.services.inventory import adjust_stock
from app.services.purchasing import (STOCK_UPLOAD_SUPPLIER_CODE, approve_purchase_order,
                                     submit_purchase_order,
                                     cancel_purchase_order, create_stock_upload_order,
                                     receive_purchase_order)
from app.services.reports import purchasing_report


async def _setup(engine):
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return async_sessionmaker(engine, expire_on_commit=False)


async def _tenant_branch_product(db):
    tenant = Tenant(name="Upsert Tenant", slug=f"upsert-{uuid.uuid4().hex[:8]}")
    db.add(tenant)
    await db.flush()
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    product = Product(tenant_id=tenant.id, sku="OIL-1", name="Skeenpoint body oil",
                      selling_price=Decimal("7500.00"), cost_price=Decimal("5000.00"))
    db.add_all([branch, product])
    await db.flush()
    # 2 units left on the shelf at the old cost, in their own batch.
    await adjust_stock(db, tenant.id, {
        "branch_id": str(branch.id), "product_id": str(product.id), "quantity": "2",
        "movement_type": "receive", "batch_number": "OLD-B1", "unit_cost": "5000",
    }, "test-device")
    # Committed: a rolled-back upload must not discard the opening state.
    await db.commit()
    return tenant, branch, product


@pytest.mark.asyncio
async def test_upload_creates_draft_order_without_touching_stock():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant, branch, product = await _tenant_branch_product(db)

        result = await create_stock_upload_order(db, tenant.id, {
            "branch_id": str(branch.id), "source_reference": "Oct restock",
            "reason": "New delivery",
            "items": [
                {"stock_code": "OIL-1", "quantity": "4", "unit_cost": "6500",
                 "selling_price": "7800"},
                {"stock_code": "AZAG001", "name": "Azaleic acid gel 20%",
                 "quantity": "3", "unit_cost": "8500", "selling_price": "12000",
                 "expiry_date": "2027-06-30"},
            ],
        }, uuid.uuid4(), "test-device", can_create_products=True)
        await db.commit()

        assert result["status"] == "draft" and result["line_count"] == 2
        assert result["created_products"] == ["AZAG001"]
        order = await db.get(PurchaseOrder, uuid.UUID(result["purchase_order_id"]))
        assert order.status == "draft"
        assert order.notes == "Stock upload Oct restock: New delivery"
        lines = {line.product_id: line for line in (await db.scalars(
            select(PurchaseOrderLine).where(
                PurchaseOrderLine.purchase_order_id == order.id))).all()}
        assert len(lines) == 2
        existing_line = lines[product.id]
        assert Decimal(existing_line.unit_cost) == Decimal("6500.00")
        assert Decimal(existing_line.selling_price) == Decimal("7800.00")

        # The uploaded product is created unsellable: receipt promotes it.
        created = await db.scalar(select(Product).where(
            Product.tenant_id == tenant.id, Product.sku == "AZAG001"))
        assert created.pos_enabled is False

        # The upload itself moved no stock and booked nothing.
        assert await db.scalar(select(StockBalance.id).where(
            StockBalance.tenant_id == tenant.id,
            StockBalance.product_id == created.id)) is None
        assert (await db.scalars(select(StockMovement).where(
            StockMovement.tenant_id == tenant.id,
            StockMovement.reference_type == "stock_upload"))).all() == []
        assert (await db.scalars(select(JournalEntry).where(
            JournalEntry.tenant_id == tenant.id,
            JournalEntry.reference_type == "stock_upload"))).all() == []
        # Prices stay on the master untouched until receipt.
        assert Decimal(product.selling_price) == Decimal("7500.00")
    await engine.dispose()


@pytest.mark.asyncio
async def test_receiving_the_upload_order_activates_stock_and_prices():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant, branch, product = await _tenant_branch_product(db)
        result = await create_stock_upload_order(db, tenant.id, {
            "branch_id": str(branch.id), "source_reference": "Oct restock",
            "reason": "New delivery",
            "items": [{"stock_code": "OIL-1", "quantity": "4", "unit_cost": "6500",
                       "selling_price": "7800"}],
        }, uuid.uuid4(), "test-device", can_create_products=True)
        order = await db.get(PurchaseOrder, uuid.UUID(result["purchase_order_id"]))
        await submit_purchase_order(db, tenant.id, order.id, None, "test-device")
        await approve_purchase_order(db, tenant.id, order.id, "test-device")
        line = (await db.scalars(select(PurchaseOrderLine).where(
            PurchaseOrderLine.purchase_order_id == order.id))).one()

        await receive_purchase_order(db, tenant.id, order.id, {
            "lines": [{"line_id": str(line.id), "quantity": "4"}],
        }, "test-device")
        await db.commit()

        # Stock arrived as a system-numbered GRN batch at the sheet's cost;
        # the two pre-existing units keep their own batch and price.
        batches = {b.batch_number: b for b in (await db.scalars(select(ProductBatch).where(
            ProductBatch.tenant_id == tenant.id, ProductBatch.product_id == product.id))).all()}
        assert set(batches) == {"OLD-B1"} | {m for m in batches if m.startswith("GRN-")}
        grn = batches[[n for n in batches if n.startswith("GRN-")][0]]
        assert Decimal(grn.quantity) == 4
        assert Decimal(grn.unit_cost) == Decimal("6500.00")
        assert Decimal(batches["OLD-B1"].quantity) == 2
        assert Decimal(batches["OLD-B1"].unit_cost) == Decimal("5000.00")
        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.product_id == product.id))
        assert Decimal(balance.quantity) == 6
        movements = (await db.scalars(select(StockMovement).where(
            StockMovement.tenant_id == tenant.id,
            StockMovement.reference_type == "purchase_order"))).all()
        assert len(movements) == 1
        assert movements[0].batch_number.startswith("GRN-")

        # Receipt promoted the sheet's prices and sellability.
        await db.refresh(product)
        assert product.pos_enabled is True
        assert Decimal(product.selling_price) == Decimal("7800.00")
        assert Decimal(product.cost_price) == Decimal("6500.00")
        history = (await db.scalars(select(ProductPriceHistory).where(
            ProductPriceHistory.product_id == product.id))).all()
        assert [record.source_type for record in history] == ["purchase_receipt"]

        # Ledger: Dr 1200 / Cr 2000 with a real payable, not the 2130 clearing.
        journal = (await db.scalars(select(JournalEntry).where(
            JournalEntry.tenant_id == tenant.id,
            JournalEntry.reference_type == "purchase_receive"))).one()
        lines = (await db.scalars(select(JournalLine).where(
            JournalLine.journal_entry_id == journal.id))).all()
        assert sum(Decimal(l.debit) for l in lines) == Decimal("26000.00")
        assert sum(Decimal(l.credit) for l in lines) == Decimal("26000.00")
        payable = (await db.scalars(select(Payable).where(
            Payable.tenant_id == tenant.id))).one()
        assert Decimal(payable.amount) == Decimal("26000.00")
    await engine.dispose()


@pytest.mark.asyncio
async def test_reused_batch_number_rejects_the_whole_upload():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant, branch, product = await _tenant_branch_product(db)
        tenant_id, product_id = tenant.id, product.id

        with pytest.raises(ValueError, match="already in use"):
            await create_stock_upload_order(db, tenant.id, {
                "branch_id": str(branch.id), "source_reference": "Bad sheet",
                "reason": "Reusing an old batch number must not reprice it",
                "items": [{"stock_code": "OIL-1", "quantity": "4", "unit_cost": "6500",
                           "batch_number": "OLD-B1"}],
            }, uuid.uuid4(), "test-device", can_create_products=True)
        await db.rollback()

        # Nothing was written: no draft order, no catalogue change.
        assert (await db.scalars(select(PurchaseOrder).where(
            PurchaseOrder.tenant_id == tenant_id))).all() == []
        fresh = await db.scalar(select(Product).where(Product.id == product_id)
                                .execution_options(populate_existing=True))
        assert Decimal(fresh.selling_price) == Decimal("7500.00")
    await engine.dispose()


@pytest.mark.asyncio
async def test_row_errors_are_collected_and_nothing_posts():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Error Tenant", slug=f"error-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        db.add(branch)
        await db.flush()

        with pytest.raises(ValueError) as caught:
            await create_stock_upload_order(db, tenant.id, {
                "branch_id": str(branch.id), "source_reference": "Mixed sheet",
                "reason": "Unknown code without a name",
                "items": [
                    {"stock_code": "GHOST-1", "quantity": "1", "unit_cost": "100"},
                    {"stock_code": "GHOST-1", "quantity": "2", "unit_cost": "100"},
                    {"stock_code": "NEW-1", "name": "New product", "quantity": "1",
                     "unit_cost": "100"},
                ],
            }, uuid.uuid4(), "test-device", can_create_products=True)
        message = str(caught.value)
        assert "unknown stock code" in message
        assert "appears more than once" in message
    await engine.dispose()


@pytest.mark.asyncio
async def test_product_creation_requires_permission():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Perm Tenant", slug=f"perm-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        db.add(branch)
        await db.flush()

        # A known product still lands on the draft order without catalogue rights.
        known = Product(tenant_id=tenant.id, sku="KNOWN-1", name="Known item",
                        selling_price=Decimal("100.00"), cost_price=Decimal("50.00"))
        db.add(known)
        await db.flush()

        result = await create_stock_upload_order(db, tenant.id, {
            "branch_id": str(branch.id), "source_reference": "Refill",
            "reason": "Staff without catalogue rights restocking",
            "items": [{"stock_code": "KNOWN-1", "quantity": "5", "unit_cost": "50"}],
        }, uuid.uuid4(), "test-device", can_create_products=False)
        await db.commit()
        assert result["created_products"] == [] and result["line_count"] == 1

        with pytest.raises(ValueError, match="catalogue product permission"):
            await create_stock_upload_order(db, tenant.id, {
                "branch_id": str(branch.id), "source_reference": "Refill 2",
                "reason": "Attempt to create without permission",
                "items": [{"stock_code": "NEW-9", "name": "Mystery item",
                           "quantity": "1", "unit_cost": "10"}],
            }, uuid.uuid4(), "test-device", can_create_products=False)
    await engine.dispose()


@pytest.mark.asyncio
async def test_duplicate_reference_is_rejected_but_a_new_reason_uploads():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Idem Tenant", slug=f"idem-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        db.add(branch)
        await db.flush()
        items = [{"stock_code": "ITEM-1", "name": "Some item",
                  "quantity": "2", "unit_cost": "500"}]
        first = await create_stock_upload_order(db, tenant.id, {
            "branch_id": str(branch.id), "source_reference": "Sheet X",
            "reason": "Retry must not double-post", "items": items,
        }, uuid.uuid4(), "test-device", can_create_products=True)
        await db.commit()
        with pytest.raises(ValueError, match="already been posted"):
            await create_stock_upload_order(db, tenant.id, {
                "branch_id": str(branch.id), "source_reference": "Sheet X",
                "reason": "Retry must not double-post", "items": items,
            }, uuid.uuid4(), "test-device", can_create_products=True)
        # A deliberately different reason is a new upload, not a retry.
        second = await create_stock_upload_order(db, tenant.id, {
            "branch_id": str(branch.id), "source_reference": "Sheet X",
            "reason": "Top-up delivery the same day", "items": items,
        }, uuid.uuid4(), "test-device", can_create_products=True)
        assert second["purchase_order_id"] != first["purchase_order_id"]
    await engine.dispose()


@pytest.mark.asyncio
async def test_cancelling_a_draft_clears_the_stale_queue_and_blocks_receipt():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Cancel Tenant", slug=f"cancel-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        db.add(branch)
        await db.flush()
        result = await create_stock_upload_order(db, tenant.id, {
            "branch_id": str(branch.id), "source_reference": "Mistake",
            "reason": "Uploaded the wrong sheet",
            "items": [{"stock_code": "ITEM-1", "name": "Some item",
                       "quantity": "2", "unit_cost": "500"}],
        }, uuid.uuid4(), "test-device", can_create_products=True)
        order = await db.get(PurchaseOrder, uuid.UUID(result["purchase_order_id"]))

        stale = await purchasing_report(db, tenant.id)
        assert stale["stale_open_orders"] == 0  # brand-new draft is not stale yet

        cancelled = await cancel_purchase_order(db, tenant.id, order.id,
                                                {"reason": "wrong sheet"}, "test-device")
        await db.commit()
        assert cancelled["status"] == "cancelled"

        with pytest.raises(ValueError, match="only draft purchase orders"):
            await cancel_purchase_order(db, tenant.id, order.id, {}, "test-device")

        with pytest.raises(ValueError, match="not available for receiving"):
            await receive_purchase_order(db, tenant.id, order.id, {
                "lines": [{"line_id": str((await db.scalars(
                    select(PurchaseOrderLine.id).where(
                        PurchaseOrderLine.purchase_order_id == order.id))).first()),
                    "quantity": "1"}],
            }, "test-device")
        await db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_stock_upload_supplier_bucket_is_created_once():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Bucket Tenant", slug=f"bucket-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        db.add(branch)
        await db.flush()
        items = [{"stock_code": "ITEM-1", "name": "Some item",
                  "quantity": "1", "unit_cost": "500"}]
        first = await create_stock_upload_order(db, tenant.id, {
            "branch_id": str(branch.id), "source_reference": "S1",
            "reason": "first", "items": items,
        }, uuid.uuid4(), "test-device", can_create_products=True)
        second = await create_stock_upload_order(db, tenant.id, {
            "branch_id": str(branch.id), "source_reference": "S2",
            "reason": "second", "items": items,
        }, uuid.uuid4(), "test-device", can_create_products=True)
        await db.commit()
        assert first["supplier_id"] == second["supplier_id"]
        supplier = await db.get(Supplier, uuid.UUID(first["supplier_id"]))
        assert supplier.code == STOCK_UPLOAD_SUPPLIER_CODE
        assert supplier.active is True
    await engine.dispose()


@pytest.mark.asyncio
async def test_upsert_route_wiring_passes_every_argument():
    """The route must call the service with all six arguments.

    Regression test: the route once dropped device_id, so every real upload
    crashed with a TypeError while all service-level tests stayed green.
    """
    import httpx
    from app.core.security import CurrentActor, current_actor
    from app.db.session import get_db
    from app.main import app

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant = Tenant(name="Wire Tenant", slug=f"wire-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        db.add(branch)
        await db.commit()

        async def override_db():
            yield db

        actor = CurrentActor(user_id=uuid.uuid4(), tenant_id=tenant.id, role="owner",
                             branch_ids={branch.id}, attributes={}, membership_attributes={})

        async def override_actor():
            return actor

        import app.api.inventory as inventory_api

        captured: dict = {}

        async def fake_authorize(*args, **kwargs):
            return None

        async def fake_has_permission(*args, **kwargs):
            return True

        def fake_branch_access(*args, **kwargs):
            return None

        async def fake_upload_order(db, tenant_id, payload, user_id, device_id, can_create):
            captured.update(user_id=user_id, device_id=device_id, can_create=can_create,
                            payload=payload)
            return {"purchase_order_id": "po", "order_number": "PO-X", "status": "draft",
                    "subtotal": "0", "created_products": [], "line_count": 1,
                    "supplier_id": "s"}

        monkeypatches = [
            (inventory_api, "authorize", fake_authorize),
            (inventory_api, "has_permission", fake_has_permission),
            (inventory_api, "assert_branch_access", fake_branch_access),
            (inventory_api, "create_stock_upload_order", fake_upload_order),
        ]
        saved = [(module, name, getattr(module, name)) for module, name, _ in monkeypatches]
        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[current_actor] = override_actor
        try:
            for module, name, replacement in monkeypatches:
                setattr(module, name, replacement)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                response = await client.post("/api/v1/inventory/upsert", json={
                    "branch_id": str(branch.id), "source_reference": "WIRE-1",
                    "reason": "route wiring check",
                    "items": [{"stock_code": "WIRE-1", "quantity": "1", "unit_cost": "5"}],
                })
            assert response.status_code == 200, response.text
            assert captured["device_id"] == str(actor.user_id)
            assert captured["user_id"] == actor.user_id
            assert captured["can_create"] is True
        finally:
            for module, name, original in saved:
                setattr(module, name, original)
            app.dependency_overrides.pop(get_db, None)
            app.dependency_overrides.pop(current_actor, None)
    await engine.dispose()
