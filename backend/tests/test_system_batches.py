"""Batch numbers are always system-assigned on stock receipts.

Every receipt lands in a numbered batch (GRN- for PO receipts, RCPT- for
manual receipts, UP- for bulk imports) at that receipt's cost, so COGS
follows real costs. Supplied numbers (offline replay, API clients) are
honoured; an expiry date no longer requires a typed batch.
"""
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.base import Base
from app.models.catalog import Product
from app.models.inventory import ProductBatch
from app.models.organization import Branch, Tenant
from app.models.purchasing import PurchaseOrder, PurchaseOrderLine, Supplier
from app.services.inventory import receive_opening_stock, receive_stock
from app.services.purchasing import receive_purchase_order


async def _setup(engine):
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return async_sessionmaker(engine, expire_on_commit=False)


async def _tenant_branch(db):
    tenant = Tenant(name="Batch Tenant", slug=f"batch-{uuid.uuid4().hex[:8]}")
    db.add(tenant)
    await db.flush()
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    db.add(branch)
    await db.flush()
    return tenant, branch


def _prefixes(batches):
    return {batch.batch_number.split("-")[0] for batch in batches}


@pytest.mark.asyncio
async def test_po_receipt_without_batch_gets_system_grn_batches():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant, branch = await _tenant_branch(db)
        supplier = Supplier(tenant_id=tenant.id, name="Beauty Supplies Ltd", code="BS-1")
        product = Product(tenant_id=tenant.id, sku="LOT-1", name="Radiant lotion",
                          selling_price=Decimal(16000), cost_price=Decimal(11000))
        db.add_all([supplier, product])
        await db.flush()
        order = PurchaseOrder(tenant_id=tenant.id, branch_id=branch.id,
                              supplier_id=supplier.id, order_number=f"PO-{uuid.uuid4().hex[:8]}",
                              status="approved")
        db.add(order)
        await db.flush()
        line = PurchaseOrderLine(purchase_order_id=order.id, product_id=product.id,
                                 ordered_quantity=Decimal(4), unit_cost=Decimal(11000))
        db.add(line)
        await db.flush()

        await receive_purchase_order(db, tenant.id, order.id, {
            "lines": [{"line_id": str(line.id), "quantity": "4",
                       "batch_number": None, "expiry_date": "2030-06-30"}],
        }, "test-device")
        await db.commit()

        batches = (await db.scalars(select(ProductBatch).where(
            ProductBatch.tenant_id == tenant.id, ProductBatch.product_id == product.id))).all()
        # Previously this receipt would have landed completely unbatched.
        assert len(batches) == 1
        assert batches[0].batch_number.startswith("GRN-")
        assert Decimal(batches[0].quantity) == 4
        assert Decimal(batches[0].unit_cost) == Decimal(11000)
        assert batches[0].expiry_date is not None
        assert "GRN" in _prefixes(batches)
    await engine.dispose()


@pytest.mark.asyncio
async def test_po_receipt_with_supplied_batch_is_honoured():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant, branch = await _tenant_branch(db)
        supplier = Supplier(tenant_id=tenant.id, name="Oil Dist", code="OD-1")
        product = Product(tenant_id=tenant.id, sku="OIL-9", name="Body oil",
                          selling_price=Decimal(12000), cost_price=Decimal(6000))
        db.add_all([supplier, product])
        await db.flush()
        order = PurchaseOrder(tenant_id=tenant.id, branch_id=branch.id,
                              supplier_id=supplier.id, order_number=f"PO-{uuid.uuid4().hex[:8]}",
                              status="approved")
        db.add(order)
        await db.flush()
        line = PurchaseOrderLine(purchase_order_id=order.id, product_id=product.id,
                                 ordered_quantity=Decimal(5), unit_cost=Decimal(6000))
        db.add(line)
        await db.flush()

        await receive_purchase_order(db, tenant.id, order.id, {
            "lines": [{"line_id": str(line.id), "quantity": "5",
                       "batch_number": "SUPPLIER-BATCH-77", "expiry_date": None}],
        }, "test-device")
        await db.commit()

        batch = await db.scalar(select(ProductBatch).where(
            ProductBatch.tenant_id == tenant.id, ProductBatch.product_id == product.id))
        assert batch is not None and batch.batch_number == "SUPPLIER-BATCH-77"
    await engine.dispose()


@pytest.mark.asyncio
async def test_manual_receipt_without_batch_gets_rcpt_batch():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant, branch = await _tenant_branch(db)
        product = Product(tenant_id=tenant.id, sku="GEL-1", name="Shower gel",
                          selling_price=Decimal(13000), cost_price=Decimal(6500))
        db.add(product)
        await db.flush()

        await receive_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "4", "batch_number": None, "expiry_date": None,
            "unit_cost": "6500", "source_reference": "STORE-DEL-12",
            "reason": "Verified delivery", "receipt_type": "adjustment",
        }, "test-device")
        await db.commit()

        batch = await db.scalar(select(ProductBatch).where(
            ProductBatch.tenant_id == tenant.id, ProductBatch.product_id == product.id))
        assert batch is not None and batch.batch_number.startswith("RCPT-")
        assert Decimal(batch.unit_cost) == Decimal("6500.00")
    await engine.dispose()


@pytest.mark.asyncio
async def test_bulk_receive_without_batch_gets_up_batches():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = await _setup(engine)
    async with sessions() as db:
        tenant, branch = await _tenant_branch(db)
        product_a = Product(tenant_id=tenant.id, sku="BULK-A", name="Bulk item A",
                            selling_price=Decimal(100), cost_price=Decimal(50))
        product_b = Product(tenant_id=tenant.id, sku="BULK-B", name="Bulk item B",
                            selling_price=Decimal(200), cost_price=Decimal(90))
        db.add_all([product_a, product_b])
        await db.flush()

        await receive_opening_stock(db, tenant.id, {
            "branch_id": str(branch.id), "source_reference": "OPEN-1", "reason": "First load",
            "items": [
                {"stock_code": "BULK-A", "quantity": "10", "unit_cost": "50"},
                {"stock_code": "BULK-B", "quantity": "6", "unit_cost": "90"},
            ],
        }, "test-device")
        await db.commit()

        batches = (await db.scalars(select(ProductBatch).where(
            ProductBatch.tenant_id == tenant.id))).all()
        assert len(batches) == 2
        assert all(batch.batch_number.startswith("UP-") for batch in batches)
        assert len({batch.batch_number for batch in batches}) == 2
    await engine.dispose()
