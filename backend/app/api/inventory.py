import uuid
from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, assert_branch_access, current_actor
from app.db.session import get_db
from app.models.accounting import JournalEntry, JournalLine
from app.models.catalog import Product
from app.models.inventory import InventoryWriteOff, ProductBatch, StockBalance, StockMovement
from app.models.organization import Branch
from app.schemas.inventory import (
    BulkInventoryReceive,
    InventoryReceive,
    InventoryTransfer,
    InventoryWriteOffCreate,
    StockCountCreate,
)
from app.services.audit import audit
from app.services.common import account
from app.services.inventory import (
    LOW_STOCK_QUANTITY,
    post_stock_count,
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
    branch = await db.scalar(select(Branch).where(
        Branch.id == data.branch_id, Branch.tenant_id == actor.tenant_id, Branch.active.is_(True)))
    if not branch:
        raise HTTPException(404, "active branch not found")

    stock_codes = {item.stock_code.strip().upper() for item in data.items}
    products = (await db.scalars(select(Product).where(
        Product.tenant_id == actor.tenant_id, Product.sku.in_(stock_codes), Product.active.is_(True)))).all()
    products_by_code = {product.sku: product for product in products}
    unknown_codes = sorted(stock_codes - set(products_by_code))
    if unknown_codes:
        raise HTTPException(422, "unknown stock code: " + ", ".join(unknown_codes[:10]))

    for position, item in enumerate(data.items, start=1):
        if item.expiry_date and not item.batch_number:
            raise HTTPException(422, f"row {position}: batch_number is required when expiry_date is supplied")

    product_ids = [product.id for product in products]
    balances = (await db.scalars(select(StockBalance).where(
        StockBalance.tenant_id == actor.tenant_id, StockBalance.branch_id == data.branch_id,
        StockBalance.product_id.in_(product_ids)))).all()
    balances_by_product = {balance.product_id: balance for balance in balances}
    batch_rows = (await db.scalars(select(ProductBatch).where(
        ProductBatch.tenant_id == actor.tenant_id, ProductBatch.branch_id == data.branch_id,
        ProductBatch.product_id.in_(product_ids)))).all()
    batches_by_key = {(batch.product_id, batch.batch_number): batch for batch in batch_rows}

    movements: list[StockMovement] = []
    total_quantity = Decimal("0")
    for item in data.items:
        stock_code = item.stock_code.strip().upper()
        product = products_by_code[stock_code]
        balance = balances_by_product.get(product.id)
        if not balance:
            balance = StockBalance(tenant_id=actor.tenant_id, branch_id=data.branch_id,
                                   product_id=product.id, quantity=0)
            db.add(balance)
            balances_by_product[product.id] = balance
        balance.quantity = Decimal(balance.quantity or 0) + item.quantity
        if item.batch_number:
            key = (product.id, item.batch_number)
            batch = batches_by_key.get(key)
            if not batch:
                batch = ProductBatch(tenant_id=actor.tenant_id, branch_id=data.branch_id,
                                     product_id=product.id, batch_number=item.batch_number,
                                     expiry_date=item.expiry_date, quantity=0, unit_cost=item.unit_cost)
                db.add(batch)
                batches_by_key[key] = batch
            batch.quantity = Decimal(batch.quantity or 0) + item.quantity
            batch.unit_cost = item.unit_cost
            if item.expiry_date and not batch.expiry_date:
                batch.expiry_date = item.expiry_date
        movements.append(StockMovement(
            tenant_id=actor.tenant_id, branch_id=data.branch_id, product_id=product.id,
            quantity=item.quantity, unit_cost=item.unit_cost, movement_type="bulk_opening_stock",
            batch_number=item.batch_number, reference_type="bulk_stock_import",
            reason=f"{data.source_reference}: {data.reason}",
        ))
        total_quantity += item.quantity

    db.add_all(movements)
    await db.flush()
    await audit(db, actor.tenant_id, "stock.bulk_received", "stock_import", "bulk-opening-stock",
                {"branch_id": str(data.branch_id), "line_count": len(movements),
                 "total_quantity": str(total_quantity),
                 "source_reference": data.source_reference, "reason": data.reason,
                 "stock_codes": sorted(stock_codes)[:20]}, str(actor.user_id))
    amount = sum((item.quantity * item.unit_cost for item in data.items), Decimal("0"))
    if amount:
        inventory = await account(db, actor.tenant_id, "1200", "Inventory asset", "asset")
        clearing = await account(db, actor.tenant_id, "3100", "Opening inventory clearing", "equity")
        journal = JournalEntry(tenant_id=actor.tenant_id, reference_type="bulk_opening_stock",
                               reference_id=uuid.uuid4(),
                               description=f"Opening stock: {data.source_reference}")
        db.add(journal)
        await db.flush()
        db.add(JournalLine(journal_entry_id=journal.id, account_id=inventory.id, debit=amount, credit=0))
        db.add(JournalLine(journal_entry_id=journal.id, account_id=clearing.id, debit=0, credit=amount))
    await db.commit()
    return {"received": len(movements), "branch_id": str(data.branch_id),
            "total_quantity": str(total_quantity)}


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
