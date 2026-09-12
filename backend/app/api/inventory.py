import uuid
from datetime import date, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, assert_branch_access, current_actor
from app.db.session import get_db
from app.models.catalog import Product
from app.models.inventory import InventoryWriteOff, ProductBatch, StockBalance
from app.schemas.inventory import (
    BulkInventoryReceive,
    InventoryReceive,
    InventoryTransfer,
    InventoryWriteOffCreate,
    StockCountCreate,
)
from app.services.inventory import (
    LOW_STOCK_QUANTITY,
    post_stock_count,
    receive_opening_stock,
    receive_stock,
    transfer_stock,
    write_off_stock,
)
from app.services.local_replication import (
    assert_local_branch_scope,
    edge_mode_enabled,
    enqueue_local_command,
)

router = APIRouter(prefix="/inventory", tags=["inventory"])


@router.get("/balances/{branch_id}")
async def balances(branch_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "inventory.read", resource={"branch_id": str(branch_id)})
    assert_branch_access(actor, branch_id)
    rows = (await db.execute(select(Product, StockBalance).join(
        StockBalance, and_(StockBalance.product_id == Product.id,
                           StockBalance.tenant_id == actor.tenant_id,
                           StockBalance.branch_id == branch_id)).where(
            Product.tenant_id == actor.tenant_id, Product.active.is_(True)
        ).order_by(Product.name))).all()
    # Imported catalogue references have no stock balance and do not belong on
    # an inventory screen. A zero balance here means stock once existed at the
    # branch and has subsequently run out.
    return [{"product_id": str(product.id), "stock_code": product.sku, "barcode": product.barcode,
             "name": product.name, "manufacturer": product.manufacturer,
             "quantity": str(balance.quantity if balance else 0),
             "reorder_level": product.reorder_level}
            for product, balance in rows]


@router.get("/health/{branch_id}")
async def inventory_health(branch_id: uuid.UUID, expiry_within_days: int = 90,
                           actor: CurrentActor = Depends(current_actor),
                           db: AsyncSession = Depends(get_db)):
    """Operational stock warnings for replenishment and pharmacy safety."""
    await authorize(db, actor, "inventory.read", resource={"branch_id": str(branch_id)})
    assert_branch_access(actor, branch_id)
    expiry_within_days = max(1, min(expiry_within_days, 365))
    balances = (await db.execute(select(Product, StockBalance).join(
        StockBalance, and_(StockBalance.product_id == Product.id,
                           StockBalance.tenant_id == actor.tenant_id,
                           StockBalance.branch_id == branch_id)).where(
            Product.tenant_id == actor.tenant_id, Product.active.is_(True)
        ).order_by(Product.name))).all()
    low_stock = [{"product_id": str(product.id), "stock_code": product.sku, "name": product.name,
                  "quantity": str(balance.quantity if balance else 0), "reorder_level": product.reorder_level}
                 for product, balance in balances
                 if (balance.quantity if balance else 0) < LOW_STOCK_QUANTITY
                 or (balance.quantity if balance else 0) <= product.reorder_level]
    cutoff = date.today() + timedelta(days=expiry_within_days)
    batches = (await db.execute(select(ProductBatch, Product).join(
        Product, Product.id == ProductBatch.product_id).where(
            ProductBatch.tenant_id == actor.tenant_id, ProductBatch.branch_id == branch_id,
            ProductBatch.quantity > 0, ProductBatch.expiry_date.is_not(None),
            ProductBatch.expiry_date <= cutoff).order_by(ProductBatch.expiry_date))).all()
    alerts = [{"product_id": str(batch.product_id), "stock_code": product.sku, "name": product.name,
               "batch_number": batch.batch_number, "quantity": str(batch.quantity),
               "expiry_date": batch.expiry_date.isoformat(), "expired": batch.expiry_date < date.today()}
              for batch, product in batches]
    return {"low_stock": low_stock, "expiry_alerts": alerts,
            "expired_count": sum(1 for item in alerts if item["expired"]),
            "expiry_within_days": expiry_within_days}


@router.get("/batches/{branch_id}")
async def list_batches(branch_id: uuid.UUID, expired_only: bool = False,
                       actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "inventory.read", resource={"branch_id": str(branch_id)})
    assert_branch_access(actor, branch_id)
    statement = select(ProductBatch, Product).join(Product, Product.id == ProductBatch.product_id).where(
        ProductBatch.tenant_id == actor.tenant_id, ProductBatch.branch_id == branch_id,
        ProductBatch.quantity > 0)
    if expired_only:
        statement = statement.where(ProductBatch.expiry_date.is_not(None), ProductBatch.expiry_date < date.today())
    rows = (await db.execute(statement.order_by(ProductBatch.expiry_date, Product.name))).all()
    return [{"product_id": str(product.id), "stock_code": product.sku, "name": product.name,
             "manufacturer": product.manufacturer,
             "batch_number": batch.batch_number, "quantity": str(batch.quantity),
             "unit_cost": str(batch.unit_cost),
             "expiry_date": batch.expiry_date.isoformat() if batch.expiry_date else None}
            for batch, product in rows]


@router.post("/write-offs")
async def write_off(data: InventoryWriteOffCreate, actor: CurrentActor = Depends(current_actor),
                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "inventory.adjust", request=data.model_dump(mode="json"))
    assert_branch_access(actor, data.branch_id)
    result = await write_off_stock(db, actor.tenant_id, data.model_dump(mode="json"),
                                   actor.user_id, str(actor.user_id))
    await db.commit()
    return result


@router.get("/write-offs/{branch_id}")
async def list_write_offs(branch_id: uuid.UUID, limit: int = 50,
                          actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "inventory.read", resource={"branch_id": str(branch_id)})
    assert_branch_access(actor, branch_id)
    rows = (await db.execute(select(InventoryWriteOff, Product).join(
        Product, Product.id == InventoryWriteOff.product_id).where(
        InventoryWriteOff.tenant_id == actor.tenant_id, InventoryWriteOff.branch_id == branch_id,
    ).order_by(InventoryWriteOff.created_at.desc()).limit(max(1, min(limit, 200))))).all()
    return [{"id": str(item.id), "name": product.name, "stock_code": product.sku,
             "batch_number": item.batch_number, "quantity": str(item.quantity),
             "amount": str(item.amount), "reason": item.reason, "condition": item.condition,
             "created_at": item.created_at.isoformat()} for item, product in rows]


@router.post("/receive")
async def receive(data: InventoryReceive, actor: CurrentActor = Depends(current_actor),
                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "inventory.receive", request=data.model_dump(mode="json"))
    assert_branch_access(actor, data.branch_id)
    payload = data.model_dump(mode="json")
    branch_ids = [str(data.branch_id)]
    assert_local_branch_scope(branch_ids)
    result = await receive_stock(db, actor.tenant_id, payload, str(actor.user_id))
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "inventory.receive", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return result


@router.post("/bulk-receive")
async def bulk_receive(data: BulkInventoryReceive, actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    """Import opening stock in bulk, with one durable movement per CSV line."""
    await authorize(db, actor, "inventory.receive", request={"branch_id": str(data.branch_id)})
    assert_branch_access(actor, data.branch_id)
    result = await receive_opening_stock(db, actor.tenant_id, data.model_dump(mode="json"),
                                         str(actor.user_id))
    await db.commit()
    return result


@router.post("/transfers")
async def transfer(data: InventoryTransfer, actor: CurrentActor = Depends(current_actor),
                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "inventory.adjust", request=data.model_dump(mode="json"))
    assert_branch_access(actor, data.source_branch_id)
    assert_branch_access(actor, data.destination_branch_id)
    payload = data.model_dump(mode="json")
    branch_ids = [str(data.source_branch_id), str(data.destination_branch_id)]
    assert_local_branch_scope(branch_ids)
    result = await transfer_stock(db, actor.tenant_id, payload, str(actor.user_id))
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "inventory.transfer", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return result


@router.post("/counts")
async def stock_count(data: StockCountCreate, actor: CurrentActor = Depends(current_actor),
                      db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "inventory.adjust", request=data.model_dump(mode="json"))
    payload = data.model_dump(mode="json")
    branch_ids = [str(data.branch_id)]
    assert_local_branch_scope(branch_ids)
    result = await post_stock_count(db, actor.tenant_id, payload, str(actor.user_id))
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "inventory.count", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return result
