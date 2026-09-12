"""Stock counts must post balanced variance journals like every other stock mutation."""
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables
from app.core.authorization import create_default_roles
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.base import Base
from app.models.catalog import Product
from app.models.inventory import StockBalance
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.services.inventory import adjust_stock, post_stock_count


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_short_count_posts_balanced_shrinkage_journal():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="Count Tenant", slug=f"count-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        from app.core.authorization import create_default_roles as cdr  # noqa: F811
        await cdr(db, tenant.id)
        db.add(TenantSettings(tenant_id=tenant.id,
                              enabled_modules=["store", "inventory", "stock", "accounting"]))
        for module in ("store", "inventory", "stock", "accounting"):
            db.add(TenantModuleLicense(tenant_id=tenant.id, module=module, active=True,
                                       expires_at=None if False else __import__("datetime").datetime(2099, 1, 1)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-C1", name="Counted item",
                          selling_price=Decimal("10.00"), cost_price=Decimal("4.00"),
                          pos_enabled=True)
        db.add_all([branch, product])
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "10", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "4.00",
        }, "test-device")

        result = await post_stock_count(db, tenant.id, {
            "branch_id": str(branch.id), "notes": "Month-end count",
            "lines": [{"product_id": str(product.id), "counted_quantity": "8"}],
        }, "test-device")
        await db.commit()

        # Shrinkage of 2 units at the 4.00 batch cost.
        assert Decimal(result["variance_cost"]) == Decimal("-8.00")
        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
            StockBalance.product_id == product.id))
        assert balance.quantity == Decimal("8.000")

        journal = await db.scalar(select(JournalEntry).where(
            JournalEntry.reference_type == "stock_count",
            JournalEntry.reference_id == uuid.UUID(result["stock_count_id"])))
        assert journal is not None
        lines = (await db.scalars(select(JournalLine).where(
            JournalLine.journal_entry_id == journal.id))).all()
        assert len(lines) == 2
        shrinkage = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "5300"))
        inventory = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "1200"))
        debit_line = next(line for line in lines if line.debit > 0)
        credit_line = next(line for line in lines if line.credit > 0)
        assert debit_line.account_id == shrinkage.id and debit_line.debit == Decimal("8.00")
        assert credit_line.account_id == inventory.id and credit_line.credit == Decimal("8.00")
        assert sum((line.debit for line in lines), Decimal(0)) == \
            sum((line.credit for line in lines), Decimal(0))
    await engine.dispose()


@pytest.mark.asyncio
async def test_matching_count_posts_no_journal():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="Clean Tenant", slug=f"clean-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        await create_default_roles(db, tenant.id)
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-C2", name="Clean item",
                          selling_price=Decimal("5.00"), cost_price=Decimal("2.00"),
                          pos_enabled=True)
        db.add_all([branch, product])
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "5", "movement_type": "receive", "batch_number": "B-9",
            "unit_cost": "2.00",
        }, "test-device")
        result = await post_stock_count(db, tenant.id, {
            "branch_id": str(branch.id),
            "lines": [{"product_id": str(product.id), "counted_quantity": "5"}],
        }, "test-device")
        await db.commit()
        assert Decimal(result["variance_cost"]) == Decimal("0")
        assert result["status"] == "posted"
        journal = await db.scalar(select(JournalEntry).where(
            JournalEntry.reference_type == "stock_count"))
        assert journal is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_offsetting_shortage_and_surplus_post_both_directions():
    """A net-zero count must still leave a ledger trace of each direction."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="Mixed Tenant", slug=f"mixed-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        await create_default_roles(db, tenant.id)
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        short_product = Product(tenant_id=tenant.id, sku="SKU-M1", name="Shrinking item",
                                selling_price=Decimal("9.00"), cost_price=Decimal("4.00"),
                                pos_enabled=True)
        found_product = Product(tenant_id=tenant.id, sku="SKU-M2", name="Found item",
                                selling_price=Decimal("9.00"), cost_price=Decimal("4.00"),
                                pos_enabled=True)
        db.add_all([branch, short_product, found_product])
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(short_product.id),
            "quantity": "10", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "4.00",
        }, "test-device")

        result = await post_stock_count(db, tenant.id, {
            "branch_id": str(branch.id), "notes": "Offsetting count",
            "lines": [
                {"product_id": str(short_product.id), "counted_quantity": "8"},
                {"product_id": str(found_product.id), "counted_quantity": "3"},
            ],
        }, "test-device")
        await db.commit()

        assert Decimal(result["shortage_cost"]) == Decimal("8.00")
        assert Decimal(result["surplus_cost"]) == Decimal("12.00")
        assert Decimal(result["variance_cost"]) == Decimal("4.00")
        journal = await db.scalar(select(JournalEntry).where(
            JournalEntry.reference_type == "stock_count",
            JournalEntry.reference_id == uuid.UUID(result["stock_count_id"])))
        lines = (await db.scalars(select(JournalLine).where(
            JournalLine.journal_entry_id == journal.id))).all()
        adjustments = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "5300"))
        inventory = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "1200"))
        by_account = {(line.account_id, line.debit > 0): line for line in lines}
        assert len(lines) == 4
        assert by_account[(adjustments.id, True)].debit == Decimal("8.00")
        assert by_account[(inventory.id, True)].debit == Decimal("12.00")
        assert by_account[(inventory.id, False)].credit == Decimal("8.00")
        assert by_account[(adjustments.id, False)].credit == Decimal("12.00")
        assert sum((line.debit for line in lines), Decimal(0)) == \
            sum((line.credit for line in lines), Decimal(0))
    await engine.dispose()
