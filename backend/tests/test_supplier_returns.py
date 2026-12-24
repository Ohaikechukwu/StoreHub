"""Supplier returns: stock removal, debit-note accounting, payable reduction, void."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.models.accounting import Account, FiscalPeriod, JournalEntry, Payable
from app.models.base import Base
from app.models.catalog import Product
from app.models.inventory import StockBalance
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.purchasing import Supplier
from app.models.user import User
from app.services.inventory import adjust_stock
from app.services.purchasing import (create_purchase_order, create_supplier_return,
                                     list_supplier_returns, post_supplier_invoice,
                                     void_supplier_return)


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Returns Tenant", slug=f"sr-{uuid.uuid4().hex[:8]}")
        user = User(email=f"buyer-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                    full_name="Buyer")
        db.add_all([tenant, user])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store", "accounting"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="accounting", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        supplier = Supplier(tenant_id=tenant.id, code="SUP", name="Metro Wholesale")
        product = Product(tenant_id=tenant.id, sku="SKU-R", name="Returnable item",
                          selling_price=Decimal("20.00"), cost_price=Decimal("8.00"),
                          pos_enabled=True)
        db.add_all([branch, supplier, product])
        await db.flush()
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        for code, name, kind in [("1100", "Cash at bank", "asset"), ("1200", "Inventory", "asset"),
                                 ("2000", "Accounts payable", "liability")]:
            db.add(Account(tenant_id=tenant.id, code=code, name=name, account_type=kind))
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "50", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "8.00",
        }, "test-device")
        await db.commit()
        yield db, tenant, user, branch, supplier, product
        db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_supplier_return_removes_stock_and_reduces_payables(workspace):
    db, tenant, user, branch, supplier, product = workspace
    # An open payable from a received PO invoice, so the credit note has
    # something to reduce.
    po = await create_purchase_order(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "lines": [{"product_id": str(product.id), "quantity": "40", "unit_cost": "8.00"}],
        "supplier_invoice_total": "320.00",
    }, "test-device")
    await post_supplier_invoice(db, tenant.id, uuid.UUID(po["purchase_order_id"]), "test-device")
    await db.commit()
    payable = (await db.scalars(select(Payable).where(
        Payable.tenant_id == tenant.id, Payable.supplier_id == supplier.id))).one()
    assert payable.status == "open"

    result = await create_supplier_return(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "refund_method": "credit_note", "reason": "Damaged in transit",
        "lines": [{"product_id": str(product.id), "quantity": "5"}],
    }, user.id, "test-device")
    await db.commit()
    assert Decimal(result["total"]) == Decimal("40.00")  # 5 × 8.00 cost
    balance = await db.scalar(select(StockBalance.quantity).where(
        StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
        StockBalance.product_id == product.id))
    assert Decimal(balance) == Decimal("85.00")  # 50 seed + 40 PO receipt − 5 returned
    payable = (await db.scalars(select(Payable).where(
        Payable.tenant_id == tenant.id, Payable.supplier_id == supplier.id))).one()
    assert Decimal(payable.paid_amount) == Decimal("40.00")

    journal = (await db.scalars(select(JournalEntry).where(
        JournalEntry.tenant_id == tenant.id,
        JournalEntry.reference_type == "supplier_return"))).one()
    assert "debit note" in (journal.description or "").lower() or "return" in (journal.description or "").lower()


@pytest.mark.asyncio
async def test_cash_supplier_return_records_money_owed_back(workspace):
    db, tenant, user, branch, supplier, product = workspace
    result = await create_supplier_return(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "refund_method": "cash", "reason": "Wrong item delivered",
        "lines": [{"product_id": str(product.id), "quantity": "2", "unit_cost": "8.00"}],
    }, user.id, "test-device")
    await db.commit()
    assert Decimal(result["total"]) == Decimal("16.00")
    returns = await list_supplier_returns(db, tenant.id)
    assert len(returns) == 1
    assert returns[0]["refund_method"] == "cash"
    assert returns[0]["supplier_name"] == "Metro Wholesale"


@pytest.mark.asyncio
async def test_void_restores_stock_and_supplier_balance(workspace):
    db, tenant, user, branch, supplier, product = workspace
    po = await create_purchase_order(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "lines": [{"product_id": str(product.id), "quantity": "40", "unit_cost": "8.00"}],
        "supplier_invoice_total": "320.00",
    }, "test-device")
    await post_supplier_invoice(db, tenant.id, uuid.UUID(po["purchase_order_id"]), "test-device")
    returned = await create_supplier_return(db, tenant.id, {
        "branch_id": str(branch.id), "supplier_id": str(supplier.id),
        "refund_method": "credit_note", "reason": "Mistake — wrong batch",
        "lines": [{"product_id": str(product.id), "quantity": "5"}],
    }, user.id, "test-device")
    await db.commit()

    await void_supplier_return(db, tenant.id, uuid.UUID(returned["supplier_return_id"]),
                               "Posted in error", "test-device")
    await db.commit()
    balance = await db.scalar(select(StockBalance.quantity).where(
        StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
        StockBalance.product_id == product.id))
    assert Decimal(balance) == Decimal("90.00")  # back to the pre-return level
    payable = (await db.scalars(select(Payable).where(
        Payable.tenant_id == tenant.id, Payable.supplier_id == supplier.id))).one()
    assert Decimal(payable.paid_amount) == Decimal("0.00")  # debt restored
    voided = await list_supplier_returns(db, tenant.id)
    assert voided[0]["status"] == "voided"


@pytest.mark.asyncio
async def test_validation_rejects_bad_returns(workspace):
    db, tenant, user, branch, supplier, product = workspace
    with pytest.raises(ValueError, match="reason"):
        await create_supplier_return(db, tenant.id, {
            "branch_id": str(branch.id), "supplier_id": str(supplier.id),
            "refund_method": "credit_note", "reason": "  ",
            "lines": [{"product_id": str(product.id), "quantity": "1"}],
        }, user.id, "test-device")
    with pytest.raises(ValueError, match="positive"):
        await create_supplier_return(db, tenant.id, {
            "branch_id": str(branch.id), "supplier_id": str(supplier.id),
            "refund_method": "credit_note", "reason": "Bad qty",
            "lines": [{"product_id": str(product.id), "quantity": "0"}],
        }, user.id, "test-device")
    with pytest.raises(ValueError, match="not available"):
        await create_supplier_return(db, tenant.id, {
            "branch_id": str(branch.id), "supplier_id": str(uuid.uuid4()),
            "refund_method": "credit_note", "reason": "Unknown supplier",
            "lines": [{"product_id": str(product.id), "quantity": "1"}],
        }, user.id, "test-device")
