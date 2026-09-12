"""Inventory history endpoints: counts review, transfer traceability, balances search.

D1/D2/D4 remediation — stock counts and transfers gain a read side, and the
balances listing gains search and a capped limit.
"""

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.models.base import Base
from app.models.catalog import Product
from app.models.organization import Branch, Tenant, TenantSettings
from app.api.inventory import balances, get_count, list_counts, list_transfers
from app.services.inventory import adjust_stock, post_stock_count, transfer_stock


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        tenant = Tenant(name="History Tenant", slug=f"hist-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, timezone="Africa/Lagos"))
        source = Branch(tenant_id=tenant.id, name="Source", code="SRC")
        destination = Branch(tenant_id=tenant.id, name="Destination", code="DST")
        db.add_all([source, destination])
        await db.flush()
        paracetamol = Product(tenant_id=tenant.id, sku="SKU-PARA", name="Paracetamol",
                              selling_price=Decimal("5.00"), cost_price=Decimal("2.00"),
                              pos_enabled=True)
        ibuprofen = Product(tenant_id=tenant.id, sku="SKU-IBU", name="Ibuprofen",
                            selling_price=Decimal("6.00"), cost_price=Decimal("3.00"),
                            pos_enabled=True)
        db.add_all([paracetamol, ibuprofen])
        await db.flush()
        for product in (paracetamol, ibuprofen):
            await adjust_stock(db, tenant.id, {
                "branch_id": str(source.id), "product_id": str(product.id),
                "quantity": "10", "movement_type": "receive", "batch_number": "B-1",
                "unit_cost": "2.00",
            }, "test-device")
        yield db, tenant, source, destination, paracetamol, ibuprofen
    await engine.dispose()


def actor_for(tenant_id):
    return SimpleNamespace(tenant_id=tenant_id, user_id=uuid.uuid4(), branch_ids=set())


async def allow(_db, _actor, _permission, **_kwargs):
    return None


async def allow(_db, _actor, _permission, **_kwargs):
    return None


@pytest.mark.asyncio
async def test_counts_list_and_detail_expose_the_review_trail(workspace, monkeypatch):
    db, tenant, source, _destination, paracetamol, ibuprofen = workspace
    await post_stock_count(db, tenant.id, {
        "branch_id": str(source.id), "notes": "Month-end sheet",
        "lines": [
            {"product_id": str(paracetamol.id), "counted_quantity": "9"},
            {"product_id": str(ibuprofen.id), "counted_quantity": "12"},
        ],
    }, "test-device")
    await db.commit()

    monkeypatch.setattr("app.api.inventory.authorize", allow)
    actor = actor_for(tenant.id)
    counts = await list_counts(None, 50, actor, db)
    assert len(counts) == 1
    assert counts[0]["branch_name"] == "Source"
    assert counts[0]["line_count"] == 2
    assert counts[0]["notes"] == "Month-end sheet"

    detail = await get_count(uuid.UUID(counts[0]["id"]), actor, db)
    assert detail["journal_entry_id"], "the variance journal should be linked"
    by_sku = {line["stock_code"]: line for line in detail["lines"]}
    assert Decimal(by_sku["SKU-PARA"]["expected_quantity"]) == Decimal("10.000")
    assert Decimal(by_sku["SKU-PARA"]["counted_quantity"]) == Decimal("9.000")
    assert Decimal(by_sku["SKU-PARA"]["variance"]) == Decimal("-1.000")
    assert Decimal(by_sku["SKU-IBU"]["variance"]) == Decimal("2.000")

    # Branch filter scopes the list.
    other = await list_counts(uuid.UUID(counts[0]["branch_id"]), 50, actor, db)
    assert len(other) == 1


@pytest.mark.asyncio
async def test_transfer_history_lists_movements_with_lines(workspace, monkeypatch):
    db, tenant, source, destination, paracetamol, _ibuprofen = workspace
    await transfer_stock(db, tenant.id, {
        "source_branch_id": str(source.id), "destination_branch_id": str(destination.id),
        "lines": [{"product_id": str(paracetamol.id), "quantity": "4",
                   "batch_number": "B-1"}],
        "reference": "DISPATCH-9",
    }, "test-device")
    await db.commit()

    from app.api.inventory import authorize as _authorize  # noqa: F401

    monkeypatch.setattr("app.api.inventory.authorize", allow)
    transfers = await list_transfers(None, 50, actor_for(tenant.id), db)
    assert len(transfers) == 1
    record = transfers[0]
    assert record["reference"] == "DISPATCH-9"
    assert record["source_branch_id"] == str(source.id)
    assert record["destination_branch_id"] == str(destination.id)
    assert record["lines"] == [{"product_id": str(paracetamol.id), "stock_code": "SKU-PARA",
                                "name": "Paracetamol", "quantity": "4.000",
                                "batch_number": "B-1"}]

    # Branch filter matches either leg of the movement.
    by_source = await list_transfers(source.id, 50, actor_for(tenant.id), db)
    by_destination = await list_transfers(destination.id, 50, actor_for(tenant.id), db)
    assert len(by_source) == len(by_destination) == 1


@pytest.mark.asyncio
async def test_balances_support_search_and_limit(workspace, monkeypatch):
    db, tenant, source, _destination, _paracetamol, _ibuprofen = workspace
    await db.commit()
    monkeypatch.setattr("app.api.inventory.authorize", allow)
    actor = actor_for(tenant.id)

    everything = await balances(source.id, None, None, actor, db)
    assert [row["stock_code"] for row in everything] == ["SKU-IBU", "SKU-PARA"]

    searched = await balances(source.id, "para", None, actor, db)
    assert [row["stock_code"] for row in searched] == ["SKU-PARA"]

    limited = await balances(source.id, None, 1, actor, db)
    assert len(limited) == 1
