"""Reorder suggestions: thresholds, order-up-to targets, draft PO bridge."""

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
from app.models.purchasing import PurchaseOrder, Supplier
from app.models.user import User
from app.services.inventory import adjust_stock
from app.services.purchasing import (create_purchase_order, draft_purchase_order_from_suggestions,
                                     reorder_suggestions)


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Reorder Tenant", slug=f"ro-{uuid.uuid4().hex[:8]}")
        user = User(email=f"buyer-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                    full_name="Buyer")
        db.add_all([tenant, user])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        supplier = Supplier(tenant_id=tenant.id, code="SUP", name="Main Supplier")
        db.add_all([branch, supplier])
        await db.flush()
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))

        def product(sku, level, cost="5.00"):
            return Product(tenant_id=tenant.id, sku=sku, name=f"Item {sku}",
                           selling_price=Decimal("10.00"), cost_price=Decimal(cost),
                           reorder_level=level, pos_enabled=True)

        below = product("BELOW", 10)               # on hand 5, no max → target 20, suggest 15
        below.target_max = None
        with_max = product("WITHMAX", 10)          # on hand 2, max 40 → suggest 38
        with_max.reorder_max = 40
        above = product("ABOVE", 5)                # on hand 9 > level → excluded
        untracked = product("UNTRACKED", 0)        # level 0 → excluded
        db.add_all([below, with_max, above, untracked])
        await db.flush()
        for entry, quantity in ((below, 5), (with_max, 2), (above, 9), (untracked, 50)):
            await adjust_stock(db, tenant.id, {
                "branch_id": str(branch.id), "product_id": str(entry.id),
                "quantity": str(quantity), "movement_type": "receive",
                "batch_number": f"B-{entry.sku}", "unit_cost": "5.00",
            }, "test-device")
        await db.commit()
        yield db, tenant, user, branch, supplier, below, with_max, above, untracked
        db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_suggestions_honor_levels_targets_and_exclusions(workspace):
    db, tenant, user, branch, supplier, below, with_max, above, untracked = workspace
    suggestions = {item["sku"]: item for item in await reorder_suggestions(db, tenant.id, branch.id)}
    assert set(suggestions) == {"BELOW", "WITHMAX"}  # above-level and untracked excluded
    assert Decimal(suggestions["BELOW"]["suggested_quantity"]) == Decimal("15")      # 2× level − on hand
    assert Decimal(suggestions["WITHMAX"]["suggested_quantity"]) == Decimal("38")    # max 40 − on hand 2
    assert Decimal(suggestions["WITHMAX"]["target"]) == Decimal("40")
    assert suggestions["BELOW"]["supplier_id"] is None             # never purchased yet


@pytest.mark.asyncio
async def test_last_supplier_is_attributed_to_the_suggestion(workspace):
    db, tenant, user, branch, supplier, below, *_ = workspace
    await create_purchase_order(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "lines": [{"product_id": str(below.id), "quantity": "10", "unit_cost": "5.00"}],
    }, "test-device")
    await db.commit()
    suggestions = {item["sku"]: item for item in await reorder_suggestions(db, tenant.id, branch.id)}
    assert suggestions["BELOW"]["supplier_id"] == str(supplier.id)
    assert suggestions["BELOW"]["supplier_name"] == "Main Supplier"
    assert suggestions["WITHMAX"]["supplier_id"] is None


@pytest.mark.asyncio
async def test_draft_po_from_suggestions_creates_a_draft_order(workspace):
    db, tenant, user, branch, supplier, below, with_max, *_ = workspace
    result = await draft_purchase_order_from_suggestions(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "items": [
            {"product_id": str(below.id), "quantity": "15", "unit_cost": below.cost_price},
            {"product_id": str(with_max.id), "quantity": "38", "unit_cost": with_max.cost_price},
        ],
    }, "test-device")
    await db.commit()
    order = await db.get(PurchaseOrder, uuid.UUID(result["purchase_order_id"]))
    assert order.status == "draft"
    assert "reorder suggestions" in order.notes
    with pytest.raises(ValueError, match="select at least one"):
        await draft_purchase_order_from_suggestions(db, tenant.id, {
            "branch_id": str(branch.id), "supplier_id": str(supplier.id), "items": [],
        }, "test-device")
