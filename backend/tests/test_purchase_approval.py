"""PO approval workflow and supplier-sheet parsing."""

import io
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from openpyxl import Workbook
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
from app.services.purchasing import (approve_purchase_order, create_purchase_order,
                                     list_purchase_orders, parse_purchase_document,
                                     receive_purchase_order, reject_purchase_order,
                                     submit_purchase_order)


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Approval Tenant", slug=f"pa-{uuid.uuid4().hex[:8]}")
        creator = User(email=f"buyer-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                       full_name="Buyer One")
        approver = User(email=f"manager-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                        full_name="Manager Two")
        db.add_all([tenant, creator, approver])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        supplier = Supplier(tenant_id=tenant.id, code="SUP", name="Supplier Co")
        product = Product(tenant_id=tenant.id, sku="SKU-PA", name="Purchasable",
                          selling_price=Decimal("20.00"), cost_price=Decimal("8.00"),
                          pos_enabled=True)
        db.add_all([branch, supplier, product])
        await db.flush()
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        await db.commit()
        yield db, tenant, creator, approver, branch, supplier, product
        db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_full_approval_cycle_with_separation_of_duties(workspace):
    db, tenant, creator, approver, branch, supplier, product = workspace
    order = await create_purchase_order(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "lines": [{"product_id": str(product.id), "quantity": "10", "unit_cost": "8.00"}],
    }, "test-device", user_id=creator.id)
    await db.commit()
    stored = await db.get(PurchaseOrder, uuid.UUID(order["purchase_order_id"]))
    assert stored.status == "draft"
    assert stored.created_by_user_id == creator.id

    # The creator cannot approve their own draft — and cannot approve at all
    # before it is submitted.
    with pytest.raises(ValueError, match="sent for approval"):
        await approve_purchase_order(db, tenant.id, stored.id, "test-device",
                                     approver_user_id=creator.id)
    submitted = await submit_purchase_order(db, tenant.id, stored.id, creator.id, "test-device")
    assert submitted["status"] == "pending_approval"
    await db.commit()

    with pytest.raises(ValueError, match="cannot approve a purchase order you raised"):
        await approve_purchase_order(db, tenant.id, stored.id, "test-device",
                                     approver_user_id=creator.id)
    # Receiving before approval is still blocked by the status gate.
    with pytest.raises(ValueError, match="not available for receiving"):
        await receive_purchase_order(db, tenant.id, stored.id, {
            "lines": [{"line_id": "00000000-0000-0000-0000-000000000000", "quantity": "1"}],
        }, "test-device")

    approved = await approve_purchase_order(db, tenant.id, stored.id, "test-device",
                                            approver_user_id=approver.id)
    await db.commit()
    assert approved["status"] == "approved"
    stored = await db.get(PurchaseOrder, stored.id)
    assert stored.approved_by_user_id == approver.id
    queue = await list_purchase_orders(db, tenant.id, status="pending_approval")
    assert queue == []


@pytest.mark.asyncio
async def test_rejection_returns_to_draft_with_reason(workspace):
    db, tenant, creator, approver, branch, supplier, product = workspace
    order = await create_purchase_order(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "lines": [{"product_id": str(product.id), "quantity": "4", "unit_cost": "8.00"}],
    }, "test-device", user_id=creator.id)
    await db.commit()
    stored = await db.get(PurchaseOrder, uuid.UUID(order["purchase_order_id"]))
    await submit_purchase_order(db, tenant.id, stored.id, creator.id, "test-device")
    await db.commit()
    with pytest.raises(ValueError, match="reason"):
        await reject_purchase_order(db, tenant.id, stored.id, "  ", approver.id, "test-device")
    rejected = await reject_purchase_order(db, tenant.id, stored.id,
                                           "Quantity over budget", approver.id, "test-device")
    await db.commit()
    assert rejected["status"] == "draft"
    stored = await db.get(PurchaseOrder, stored.id)
    assert "Rejected" in (stored.notes or "") and "Quantity over budget" in stored.notes
    assert stored.submitted_at is None
    # The creator fixes and resubmits; the other approver approves.
    await submit_purchase_order(db, tenant.id, stored.id, creator.id, "test-device")
    final = await approve_purchase_order(db, tenant.id, stored.id, "test-device",
                                         approver_user_id=approver.id)
    assert final["status"] == "approved"


@pytest.mark.asyncio
async def test_empty_order_cannot_be_submitted(workspace):
    db, tenant, creator, approver, branch, supplier, product = workspace
    order = await create_purchase_order(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "lines": [{"product_id": str(product.id), "quantity": "1", "unit_cost": "8.00"}],
    }, "test-device", user_id=creator.id)
    await db.commit()
    stored = await db.get(PurchaseOrder, uuid.UUID(order["purchase_order_id"]))
    # Remove all lines to simulate an emptied draft.
    from app.models.purchasing import PurchaseOrderLine
    for line in (await db.scalars(select(PurchaseOrderLine).where(
            PurchaseOrderLine.purchase_order_id == stored.id))).all():
        await db.delete(line)
    await db.commit()
    with pytest.raises(ValueError, match="at least one item"):
        await submit_purchase_order(db, tenant.id, stored.id, creator.id, "test-device")


@pytest.mark.asyncio
async def test_xlsx_upload_parses_matches_and_flags_unmatched(workspace):
    db, tenant, creator, approver, branch, supplier, product = workspace
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Stock code", "Item name", "Qty", "Unit cost"])
    sheet.append(["SKU-PA", "Purchasable", 10, 8.0])         # matches the catalogue
    sheet.append(["NEW-1", "Brand new product", 5, 12.5])    # unmatched, still usable
    sheet.append(["", "", None, None])                        # empty row → skipped
    buffer = io.BytesIO()
    workbook.save(buffer)
    result = await parse_purchase_document(db, tenant.id, "order.xlsx", buffer.getvalue())
    assert len(result["items"]) == 2
    matched, unmatched = result["items"]
    assert matched["matched"] is True and matched["product_id"] == str(product.id)
    assert Decimal(matched["quantity"]) == Decimal("10")
    assert unmatched["matched"] is False and unmatched["product_id"] is None
    assert unmatched["name"] == "Brand new product"

    # CSV with different header spellings
    csv_content = "sku,description,qty,unit price\nSKU-PA,Purchasable,3,8.00\n".encode()
    csv_result = await parse_purchase_document(db, tenant.id, "order.csv", csv_content)
    assert len(csv_result["items"]) == 1
    assert Decimal(csv_result["items"][0]["quantity"]) == Decimal("3")

    with pytest.raises(ValueError, match="could not be read"):
        await parse_purchase_document(db, tenant.id, "broken.xlsx", b"not really xlsx")
