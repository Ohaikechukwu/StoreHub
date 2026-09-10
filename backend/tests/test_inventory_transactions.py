import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models
from app.models.base import Base
from app.models.catalog import Product
from app.models.organization import Branch, Tenant
from app.models.inventory import ProductBatch, StockBalance, StockMovement
from app.services.inventory import adjust_stock, transfer_stock


@pytest.mark.asyncio
async def test_stock_receiving_updates_balance_and_movement():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        tenant = Tenant(name="Test Tenant", slug=f"test-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-1", name="Test item",
                          selling_price=Decimal("10.00"), cost_price=Decimal("5.00"))
        db.add_all([branch, product])
        await db.flush()
        result = await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "12", "movement_type": "receive", "batch_number": "B-1",
            "expiry_date": "2030-01-01", "unit_cost": "5.00",
        }, "test-device")
        await db.commit()
        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
            StockBalance.product_id == product.id))
        assert result["balance"] == "12"
        assert balance is not None
        assert balance.quantity == Decimal("12.000")
    await engine.dispose()


@pytest.mark.asyncio
async def test_transfer_conserves_quantity_and_preserves_a_dated_batch():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        tenant = Tenant(name="Transfer Tenant", slug=f"transfer-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        source = Branch(tenant_id=tenant.id, name="Source", code="SRC")
        destination = Branch(tenant_id=tenant.id, name="Destination", code="DST")
        product = Product(tenant_id=tenant.id, sku="TRANSFER-1", name="Transfer item",
                          selling_price=Decimal("10.00"), cost_price=Decimal("5.00"))
        db.add_all([source, destination, product])
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(source.id), "product_id": str(product.id), "quantity": "10",
            "movement_type": "receive", "batch_number": "DATED-1",
            "expiry_date": "2030-01-01", "unit_cost": "4.50",
        }, "test-device")

        await transfer_stock(db, tenant.id, {
            "source_branch_id": str(source.id), "destination_branch_id": str(destination.id),
            "lines": [{"product_id": str(product.id), "quantity": "3", "batch_number": "DATED-1"}],
        }, "test-device")
        await db.commit()

        balances = {item.branch_id: item.quantity for item in (await db.scalars(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.product_id == product.id))).all()}
        batches = {item.branch_id: item for item in (await db.scalars(select(ProductBatch).where(
            ProductBatch.tenant_id == tenant.id, ProductBatch.product_id == product.id))).all()}
        movements = (await db.scalars(select(StockMovement).where(
            StockMovement.tenant_id == tenant.id, StockMovement.reference_type == "stock_transfer"))).all()

        assert balances == {source.id: Decimal("7.000"), destination.id: Decimal("3.000")}
        assert batches[source.id].quantity == Decimal("7.000")
        assert batches[destination.id].quantity == Decimal("3.000")
        assert batches[destination.id].expiry_date.isoformat() == "2030-01-01"
        assert sum(item.quantity for item in movements) == Decimal("0.000")
    await engine.dispose()
