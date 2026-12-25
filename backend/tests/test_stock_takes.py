"""Guided stock takes: snapshots, blind mode, partial saves, finalize posting."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.models.accounting import Account, FiscalPeriod
from app.models.base import Base
from app.models.catalog import Product
from app.models.inventory import StockBalance, StockTake
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.user import User
from app.services.inventory import (adjust_stock, cancel_stock_take, create_stock_take,
                                    export_stock_take, finalize_stock_take,
                                    save_stock_take_lines, stock_take_details)


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Count Tenant", slug=f"st-{uuid.uuid4().hex[:8]}")
        manager = User(email=f"mgr-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                       full_name="Manager")
        counter = User(email=f"counter-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                       full_name="Counter")
        db.add_all([tenant, manager, counter])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store", "inventory"]))
        for module in ("store", "inventory"):
            db.add(TenantModuleLicense(tenant_id=tenant.id, module=module, active=True,
                                       expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        counted_product = Product(tenant_id=tenant.id, sku="SKU-A", name="Counted item",
                                  selling_price=Decimal("30.00"), cost_price=Decimal("10.00"),
                                  pos_enabled=True)
        zero_product = Product(tenant_id=tenant.id, sku="SKU-B", name="Never stocked",
                               selling_price=Decimal("20.00"), cost_price=Decimal("6.00"),
                               pos_enabled=True)
        db.add_all([branch, counted_product, zero_product])
        await db.flush()
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        for code, name, kind in [("1200", "Inventory", "asset"), ("5000", "COGS", "expense"),
                                 ("4900", "Stock adjustments", "expense")]:
            db.add(Account(tenant_id=tenant.id, code=code, name=name, account_type=kind))
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(counted_product.id),
            "quantity": "40", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "10.00",
        }, "test-device")
        await db.commit()
        yield db, tenant, manager, counter, branch, counted_product, zero_product
        db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_snapshots_every_active_product_including_zero_stock(workspace):
    db, tenant, manager, counter, branch, counted, zero = workspace
    result = await create_stock_take(db, tenant.id, {
        "branch_id": str(branch.id), "name": "Annual count 2026", "mode": "blind",
    }, manager.id, "test-device")
    assert result["line_count"] == 2  # both active products, zero-stock included
    assert result["status"] == "counting"
    detail = await stock_take_details(db, tenant.id, uuid.UUID(result["stock_take_id"]),
                                      reveal_expected=False)
    assert detail["mode"] == "blind" and detail["status"] == "counting"
    assert detail["progress"] == {"counted": 0, "total": 2}
    # Blind discipline: expected stays hidden while counting.
    assert all("expected_snapshot" not in line for line in detail["lines"])
    with pytest.raises(ValueError, match="still counting"):
        await create_stock_take(db, tenant.id, {
            "branch_id": str(branch.id), "name": "Second take", "mode": "open",
        }, manager.id, "test-device")


@pytest.mark.asyncio
async def test_partial_saves_survive_and_finalize_posts_variances(workspace):
    db, tenant, manager, counter, branch, counted, zero = workspace
    take = await create_stock_take(db, tenant.id, {
        "branch_id": str(branch.id), "name": "Quarterly count", "mode": "blind",
    }, manager.id, "test-device")
    detail = await stock_take_details(db, tenant.id, uuid.UUID(take["stock_take_id"]),
                                      reveal_expected=False)
    lines = {line["sku"]: line for line in detail["lines"]}

    # Count one line, skip the never-stocked one. A shelf sale during the
    # count must not break finalization (variance reads the live shelf).
    await save_stock_take_lines(db, tenant.id, uuid.UUID(take["stock_take_id"]), [
        {"line_id": lines["SKU-A"]["id"], "counted_quantity": "37"},
    ], counter.id, "test-device")
    await adjust_stock(db, tenant.id, {
        "branch_id": str(branch.id), "product_id": str(counted.id),
        "quantity": "-2", "movement_type": "sale", "batch_number": "B-1",
        "unit_cost": "10.00", "reason": "sale during count",
    }, "test-device")
    with pytest.raises(ValueError, match="not been counted"):
        await finalize_stock_take(db, tenant.id, uuid.UUID(take["stock_take_id"]),
                                  manager.id, "test-device")
    await save_stock_take_lines(db, tenant.id, uuid.UUID(take["stock_take_id"]), [
        {"line_id": lines["SKU-B"]["id"], "skipped": True},
    ], counter.id, "test-device")

    result = await finalize_stock_take(db, tenant.id, uuid.UUID(take["stock_take_id"]),
                                       manager.id, "test-device")
    await db.commit()
    assert result["status"] == "posted"
    # Live shelf after the mid-count sale is 38; counted 37 → shortage 1.
    assert Decimal(result["count"]["shortage_cost"]) == Decimal("10.00")
    take = (await db.scalars(select(StockTake))).one()
    assert take.status == "posted" and take.posted_count_id is not None
    balance = await db.scalar(select(StockBalance.quantity).where(
        StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
        StockBalance.product_id == counted.id))
    assert Decimal(balance) == Decimal("37.00")

    # After posting, the blind snapshot opens for audit.
    detail = await stock_take_details(db, tenant.id, uuid.UUID(take["stock_take_id"]) if isinstance(take.id, str) else take.id,
                                      reveal_expected=False)
    assert all("expected_snapshot" in line for line in detail["lines"])


@pytest.mark.asyncio
async def test_negative_counts_and_cancel(workspace):
    db, tenant, manager, counter, branch, counted, zero = workspace
    take = await create_stock_take(db, tenant.id, {
        "branch_id": str(branch.id), "name": "Spot check", "mode": "open",
    }, manager.id, "test-device")
    detail = await stock_take_details(db, tenant.id, uuid.UUID(take["stock_take_id"]),
                                      reveal_expected=False)
    line = detail["lines"][0]
    # Open mode reveals expected from creation.
    assert "expected_snapshot" in line
    with pytest.raises(ValueError, match="cannot be negative"):
        await save_stock_take_lines(db, tenant.id, uuid.UUID(take["stock_take_id"]), [
            {"line_id": line["id"], "counted_quantity": "-1"},
        ], counter.id, "test-device")
    cancelled = await cancel_stock_take(db, tenant.id, uuid.UUID(take["stock_take_id"]),
                                        manager.id, "test-device")
    assert cancelled["status"] == "cancelled"
    with pytest.raises(ValueError, match="can be cancelled"):
        await cancel_stock_take(db, tenant.id, uuid.UUID(take["stock_take_id"]),
                                manager.id, "test-device")


@pytest.mark.asyncio
async def test_sheet_export_respects_blind_mode(workspace):
    db, tenant, manager, counter, branch, counted, zero = workspace
    take = await create_stock_take(db, tenant.id, {
        "branch_id": str(branch.id), "name": "Blind sheet", "mode": "blind",
    }, manager.id, "test-device")
    sheet = await export_stock_take(db, tenant.id, uuid.UUID(take["stock_take_id"]),
                                    include_expected=False)
    assert sheet["rows"] and all("expected" not in row for row in sheet["rows"])
    sheet_open = await export_stock_take(db, tenant.id, uuid.UUID(take["stock_take_id"]),
                                         include_expected=True)
    assert all("expected" in row for row in sheet_open["rows"])
