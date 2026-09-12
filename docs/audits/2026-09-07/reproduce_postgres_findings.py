import asyncio
import json
import uuid
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app import models
from app.models.base import Base
from app.models.organization import Tenant, Branch
from app.models.catalog import Product
from app.models.inventory import StockBalance, StockMovement
from app.models.audit import AuditEvent
from app.services.audit import audit
from app.services.sync import list_outbox
import app.services.inventory as inventory

async def main():
    engine = create_async_engine('postgresql+asyncpg:///audit_checks?host=/tmp/superstore-audit-pg-20260907&port=55439')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        tenant = Tenant(name='Audit PG', slug=f'audit-pg-{uuid.uuid4().hex}')
        db.add(tenant)
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name='Audit', code='AUD')
        product = Product(tenant_id=tenant.id, sku='AUD', name='Audit', cost_price=Decimal('5'), selling_price=Decimal('10'))
        db.add_all([branch, product])
        await db.flush()
        await inventory.adjust_stock(db, tenant.id, {'branch_id':str(branch.id), 'product_id':str(product.id), 'quantity':'10'}, 'audit')
        await db.commit()
        tenant_id, branch_id, product_id = tenant.id, branch.id, product.id
    original = inventory.get_balance
    readers = 0
    both_read = asyncio.Event()
    async def synchronized_read(*args):
        nonlocal readers
        balance = await original(*args)
        readers += 1
        if readers == 2:
            both_read.set()
        await both_read.wait()
        return balance
    inventory.get_balance = synchronized_read
    async def receipt(quantity):
        async with sessions() as db:
            await inventory.adjust_stock(db, tenant_id, {'branch_id':str(branch_id), 'product_id':str(product_id), 'quantity':str(quantity)}, 'audit')
            await db.commit()
    await asyncio.wait_for(asyncio.gather(receipt(2), receipt(3)), timeout=15)
    inventory.get_balance = original
    results = {}
    async with sessions() as db:
        balance = await original(db, tenant_id, branch_id, product_id)
        movements = (await db.scalars(select(StockMovement).where(StockMovement.tenant_id==tenant_id))).all()
        movement_total = sum(row.quantity for row in movements)
        assert movement_total == 15 and balance.quantity != 15
        results['concurrent_receipts'] = {'movement_total':str(movement_total), 'balance':str(balance.quantity)}
        try:
            await db.execute(delete(AuditEvent).where(AuditEvent.tenant_id==tenant_id))
            await db.commit()
        except IntegrityError as exc:
            results['retention_delete'] = str(exc.orig).split('\n')[0]
            await db.rollback()
        else:
            raise AssertionError('expected audit outbox foreign-key failure')
    async with sessions() as db:
        tenant = Tenant(name='Audit cursor', slug=f'audit-cursor-{uuid.uuid4().hex}')
        db.add(tenant)
        await db.commit()
        cursor_tenant = tenant.id
    async with sessions() as older, sessions() as newer, sessions() as reader:
        await audit(older, cursor_tenant, 'audit.older', 'test', 'older', {}, 'audit')
        await asyncio.sleep(0.02)
        await audit(newer, cursor_tenant, 'audit.newer', 'test', 'newer', {}, 'audit')
        await newer.commit()
        first, cursor, _ = await list_outbox(reader, cursor_tenant, None)
        await reader.commit()
        await older.commit()
        try:
            await list_outbox(reader, cursor_tenant, cursor)
        except TypeError as exc:
            results['outbox_second_pull'] = str(exc)
        else:
            raise AssertionError('expected cursor query type error')
    await engine.dispose()
    print(json.dumps(results, indent=2))

asyncio.run(main())
