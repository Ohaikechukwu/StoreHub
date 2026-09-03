import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models
from app.models.base import Base
from app.models.catalog import Product
from app.models.organization import Branch, Tenant
from app.models.inventory import StockBalance
from app.services.inventory import adjust_stock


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
