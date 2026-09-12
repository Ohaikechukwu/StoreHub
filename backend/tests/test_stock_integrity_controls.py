"""Stock posting integrity: zero-cost write-offs, bulk import linkage, receipt dedupe.

Covers the 2026-09-12 H4/H5/M1/M2 remediation: a zero-cost write-off no longer
posts a 0/0 journal, bulk opening-stock imports link their journal to their
movements through a shared import id with expiry validation and locking, manual
receipts reject repeated source references, and PO receipt totals are
quantized to exact cents at the posting boundary.
"""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.models.accounting import Account, JournalEntry, JournalLine, Payable
from app.models.base import Base
from app.models.catalog import Product
from app.models.inventory import InventoryWriteOff, StockBalance, StockMovement
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.purchasing import PurchaseOrder, PurchaseOrderLine, Supplier
from app.services.inventory import adjust_stock, receive_opening_stock, receive_stock, write_off_stock
from app.services.purchasing import receive_purchase_order


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def tenant_fixture(db):
    tenant = Tenant(name="Stock Tenant", slug=f"stock-{uuid.uuid4().hex[:8]}")
    db.add(tenant)
    await db.flush()
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    db.add(branch)
    await db.flush()
    db.add(TenantSettings(tenant_id=tenant.id, timezone="Africa/Lagos"))
    return tenant, branch


async def journal_lines(db, reference_type, reference_id):
    entry = await db.scalar(select(JournalEntry).where(
        JournalEntry.reference_type == reference_type, JournalEntry.reference_id == reference_id))
    if not entry:
        return None
    lines = (await db.scalars(select(JournalLine).where(
        JournalLine.journal_entry_id == entry.id))).all()
    accounts = {account.id: account.code for account in (await db.scalars(
        select(Account).where(Account.tenant_id == entry.tenant_id))).all()}
    return [(accounts[line.account_id], line.debit, line.credit) for line in lines]


@pytest.mark.asyncio
async def test_zero_cost_write_off_posts_stock_movement_without_a_journal():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, branch = await tenant_fixture(db)
        product = Product(tenant_id=tenant.id, sku="SKU-Z", name="Free sample item",
                          selling_price=Decimal("10.00"), cost_price=Decimal("0.00"),
                          pos_enabled=True)
        db.add(product)
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "5", "movement_type": "receive", "batch_number": "B-0",
            "unit_cost": "0",
        }, "test-device")

        result = await write_off_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "batch_number": "B-0", "quantity": "5", "condition": "expired",
            "reason": "Expired with no carrying value",
        }, uuid.uuid4(), "test-device")
        await db.commit()

        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
            StockBalance.product_id == product.id))
        write_off = await db.get(InventoryWriteOff, uuid.UUID(result["write_off_id"]))
        assert balance.quantity == Decimal("0.000")
        assert write_off.amount == Decimal("0.00")
        assert result["journal_entry_id"] is None
        assert await journal_lines(db, "inventory_write_off", write_off.id) is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_bulk_import_links_journal_and_movements_and_validates_stock():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, branch = await tenant_fixture(db)
        product = Product(tenant_id=tenant.id, sku="SKU-B1", name="Bulk item",
                          selling_price=Decimal("20.00"), cost_price=Decimal("7.00"),
                          pos_enabled=True)
        db.add(product)
        await db.flush()

        with pytest.raises(ValueError, match="already-expired"):
            await receive_opening_stock(db, tenant.id, {
                "branch_id": str(branch.id),
                "items": [{"stock_code": "SKU-B1", "quantity": "2", "unit_cost": "7.00",
                           "batch_number": "B-OLD", "expiry_date": str(date.today() - timedelta(days=1))}],
                "source_reference": "OPEN-1", "reason": "Initial load",
            }, "test-device")

        result = await receive_opening_stock(db, tenant.id, {
            "branch_id": str(branch.id),
            "items": [
                {"stock_code": "SKU-B1", "quantity": "10", "unit_cost": "7.00",
                 "batch_number": "B-1", "expiry_date": "2030-01-01"},
                {"stock_code": "SKU-B1", "quantity": "5", "unit_cost": "7.005",
                 "batch_number": "B-2"},
            ],
            "source_reference": "OPEN-1", "reason": "Initial load",
        }, "test-device")
        await db.commit()

        # Journal and movements share the import id: the Dr 1200 entry traces
        # back to the exact movements that justify it.
        import_id = uuid.UUID(result["import_id"])
        movements = (await db.scalars(select(StockMovement).where(
            StockMovement.reference_type == "bulk_opening_stock",
            StockMovement.reference_id == import_id))).all()
        assert len(movements) == 2
        lines = await journal_lines(db, "bulk_opening_stock", import_id)
        assert lines is not None
        inventory_debit = sum((debit for code, debit, _ in lines if code == "1200"), Decimal(0))
        clearing_credit = sum((credit for code, _, credit in lines if code == "3100"), Decimal(0))
        # 70.00 + money(5 x money(7.005)): the unit cost is quantized before
        # pricing, so the movement cost and the journal cost always agree.
        assert inventory_debit == clearing_credit == Decimal("105.05")
        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
            StockBalance.product_id == product.id))
        assert balance.quantity == Decimal("15.000")

        with pytest.raises(ValueError, match="already been posted"):
            await receive_opening_stock(db, tenant.id, {
                "branch_id": str(branch.id),
                "items": [{"stock_code": "SKU-B1", "quantity": "1", "unit_cost": "7.00"}],
                "source_reference": "OPEN-1", "reason": "Initial load",
            }, "test-device")
        with pytest.raises(ValueError, match="unknown stock code"):
            await receive_opening_stock(db, tenant.id, {
                "branch_id": str(branch.id),
                "items": [{"stock_code": "SKU-MISSING", "quantity": "1", "unit_cost": "1.00"}],
                "source_reference": "OPEN-2", "reason": "Initial load",
            }, "test-device")
    await engine.dispose()


@pytest.mark.asyncio
async def test_manual_receipt_rejects_a_repeated_source_reference():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, branch = await tenant_fixture(db)
        product = Product(tenant_id=tenant.id, sku="SKU-R1", name="Received item",
                          selling_price=Decimal("5.00"), cost_price=Decimal("2.00"),
                          pos_enabled=True)
        db.add(product)
        await db.flush()
        payload = {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "4", "source_reference": "GRN-77", "reason": "Supplier delivery",
            "movement_type": "adjustment", "batch_number": "B-1", "unit_cost": "2.00",
        }
        await receive_stock(db, tenant.id, payload, "test-device")
        await db.commit()
        with pytest.raises(ValueError, match="already been posted"):
            await receive_stock(db, tenant.id, payload, "test-device")
        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
            StockBalance.product_id == product.id))
        assert balance.quantity == Decimal("4.000")
    await engine.dispose()


@pytest.mark.asyncio
async def test_po_receipt_quantizes_the_payable_and_journal_to_exact_cents():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, branch = await tenant_fixture(db)
        product = Product(tenant_id=tenant.id, sku="SKU-P1", name="Fraction item",
                          selling_price=Decimal("9.00"), cost_price=Decimal("1.33"),
                          pos_enabled=True)
        supplier = Supplier(tenant_id=tenant.id, code="SUP-F", name="Fraction Supplier")
        db.add_all([product, supplier])
        await db.flush()
        order = PurchaseOrder(tenant_id=tenant.id, branch_id=branch.id,
                              supplier_id=supplier.id, order_number=f"PO-{uuid.uuid4().hex[:8]}",
                              status="approved", subtotal=Decimal("13.97"))
        db.add(order)
        await db.flush()
        line = PurchaseOrderLine(purchase_order_id=order.id, product_id=product.id,
                                 ordered_quantity=Decimal("10.500"), unit_cost=Decimal("1.33"))
        db.add(line)
        await db.flush()

        result = await receive_purchase_order(db, tenant.id, order.id, {
            "lines": [{"line_id": str(line.id), "quantity": "10.5"}],
        }, "test-device")
        await db.commit()

        # 10.5 x 1.33 = 13.965 must be quantized by the application, not left
        # to database column rounding.
        assert result["received_total"] == "13.97"
        payable = (await db.scalars(select(Payable).where(
            Payable.tenant_id == tenant.id, Payable.source_id == order.id))).one()
        assert payable.amount == Decimal("13.97")
        lines = await journal_lines(db, "purchase_receive", order.id)
        assert sum((debit for code, debit, _ in lines if code == "1200"), Decimal(0)) == Decimal("13.97")
        assert sum((credit for code, _, credit in lines if code == "2000"), Decimal(0)) == Decimal("13.97")
    await engine.dispose()
