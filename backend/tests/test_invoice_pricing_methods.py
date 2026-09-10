"""Flexible selling-price entry on supplier invoice lines (manual vs markup).

A user can pick ``manual`` and enter the exact POS price, or keep the
calculated ``multiplier``/``markup_rate`` methods. Whatever was entered only
becomes the product's live price when the receipt is posted — draft lines
stay pending, matching the documented pricing flow.
"""
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.models.base import Base
from app.models.catalog import Product
from app.models.organization import Branch, Tenant
from app.models.purchasing import PurchaseOrderLine, Supplier
from app.services.purchasing import (
    add_supplier_invoice_item,
    create_supplier_invoice_draft,
    post_supplier_invoice,
)


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return async_sessionmaker(engine, expire_on_commit=False)


async def seed(db):
    tenant = Tenant(name="Pricing Test", slug=f"pricing-{uuid.uuid4().hex[:8]}")
    db.add(tenant)
    await db.flush()
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    supplier = Supplier(tenant_id=tenant.id, code="SUP-1", name="Acme Supplies")
    db.add_all([branch, supplier])
    await db.flush()
    order = await create_supplier_invoice_draft(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "supplier_invoice_total": "0",
    }, "test-device")
    return tenant, branch, order


@pytest.mark.asyncio
async def test_manual_selling_price_is_stored_verbatim():
    sessions = await make_session()
    async with sessions() as db:
        tenant, branch, order = await seed(db)
        await add_supplier_invoice_item(db, tenant.id, order.id, {
            "name": "Handmade Soap", "quantity": "10", "unit_cost": "350.00",
            "selling_price": "617.25",  # not reachable via tidy multipliers
            "pricing_method": "manual", "markup_value": None,
            "category": "general",
        }, "test-device")
        line = await db.scalar(select(PurchaseOrderLine).where(
            PurchaseOrderLine.purchase_order_id == order.id))
        assert line.selling_price == Decimal("617.25")
        assert line.pricing_method == "manual"
        assert line.markup_value is None


@pytest.mark.asyncio
@pytest.mark.parametrize("method,markup,expected", [
    ("multiplier", "1.20", "480.00"),
    ("markup_rate", "0.50", "600.00"),
])
async def test_markup_methods_still_calculate(method, markup, expected):
    sessions = await make_session()
    async with sessions() as db:
        tenant, branch, order = await seed(db)
        await add_supplier_invoice_item(db, tenant.id, order.id, {
            "name": "Calculated Item", "quantity": "5", "unit_cost": "400.00",
            "pricing_method": method, "markup_value": markup,
        }, "test-device")
        from app.models.purchasing import PurchaseOrderLine
        line = await db.scalar(select(PurchaseOrderLine).where(
            PurchaseOrderLine.purchase_order_id == order.id))
        assert line.selling_price == Decimal(expected)


@pytest.mark.asyncio
async def test_manual_requires_a_price():
    sessions = await make_session()
    async with sessions() as db:
        tenant, branch, order = await seed(db)
        with pytest.raises(ValueError, match="selling price is required"):
            await add_supplier_invoice_item(db, tenant.id, order.id, {
                "name": "No Price Item", "quantity": "1", "unit_cost": "100.00",
                "pricing_method": "manual", "markup_value": None,
            }, "test-device")


@pytest.mark.asyncio
async def test_manual_price_becomes_live_only_at_receipt():
    sessions = await make_session()
    async with sessions() as db:
        tenant, branch, order = await seed(db)
        await add_supplier_invoice_item(db, tenant.id, order.id, {
            "name": "Manual Priced Item", "quantity": "4", "unit_cost": "1000.00",
            "selling_price": "1750.00", "pricing_method": "manual",
            "markup_value": None,
        }, "test-device")
        from app.models.purchasing import PurchaseOrderLine
        line = await db.scalar(select(PurchaseOrderLine).where(
            PurchaseOrderLine.purchase_order_id == order.id))
        product = await db.get(Product, line.product_id)
        # Draft stage: master price untouched (creation-time price comes from
        # the line itself; the point is the invoice total still balances).
        order.supplier_invoice_total = Decimal("4000.00")
        receipt = await post_supplier_invoice(db, tenant.id, order.id, "test-device")
        await db.refresh(product)
        assert product.selling_price == Decimal("1750.00")
        assert product.pricing_method == "manual"
        assert product.markup_value is None
        assert Decimal(receipt["received_total"]) == Decimal("4000.00")


@pytest.mark.asyncio
async def test_manual_price_clears_an_existing_markup_at_receipt():
    sessions = await make_session()
    async with sessions() as db:
        tenant, branch, order = await seed(db)
        product = Product(
            tenant_id=tenant.id, sku="MARKUP-TO-MANUAL", name="Existing Item",
            selling_price=Decimal("120.00"), cost_price=Decimal("100.00"),
            pricing_method="multiplier", markup_value=Decimal("1.20"),
        )
        db.add(product)
        await db.flush()
        await add_supplier_invoice_item(db, tenant.id, order.id, {
            "product_id": str(product.id), "name": product.name,
            "quantity": "2", "unit_cost": "100.00", "selling_price": "149.99",
            "pricing_method": "manual", "markup_value": None,
        }, "test-device")
        order.supplier_invoice_total = Decimal("200.00")
        await post_supplier_invoice(db, tenant.id, order.id, "test-device")
        await db.refresh(product)
        assert product.selling_price == Decimal("149.99")
        assert product.pricing_method == "manual"
        assert product.markup_value is None
