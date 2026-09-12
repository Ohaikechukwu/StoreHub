"""Shared authorization for initial browser commands and every retry."""

import uuid
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, assert_branch_access
from app.models.catalog import Product
from app.models.organization import Branch
from app.models.purchasing import PurchaseOrder

COMMAND_PERMISSIONS = {
    "inventory.receive": "inventory.receive", "inventory.adjust": "inventory.adjust",
    "inventory.transfer": "inventory.adjust", "inventory.count": "inventory.adjust",
    "purchasing.create": "purchasing.create", "purchasing.approve": "purchasing.approve",
    "purchasing.receive": "purchasing.receive", "sale.create": "sales.create",
}


async def sale_has_price_override(db: AsyncSession, tenant_id: uuid.UUID,
                                  payload: dict) -> bool:
    """Apply the same price-override rule as the live POS endpoint."""
    raw_lines = payload.get("lines", [])
    priced_lines = [line for line in raw_lines if isinstance(line, dict) and line.get("unit_price") is not None]
    if not priced_lines:
        return False
    try:
        product_ids = [uuid.UUID(str(line["product_id"])) for line in priced_lines]
        requested_prices = [(uuid.UUID(str(line["product_id"])), Decimal(str(line["unit_price"])))
                            for line in priced_lines]
    except (KeyError, ValueError, TypeError, InvalidOperation):
        # The command service will report malformed sale content as a conflict.
        return False
    products = (await db.scalars(select(Product).where(
        Product.tenant_id == tenant_id, Product.id.in_(product_ids)))).all()
    prices = {product.id: product.selling_price for product in products}
    return any(prices.get(product_id) != requested_price
               for product_id, requested_price in requested_prices)


async def authorize_sync_command(
    db: AsyncSession, actor: CurrentActor, command_type: str, payload: dict,
) -> None:
    permission = COMMAND_PERMISSIONS.get(command_type)
    if not permission:
        raise HTTPException(422, "unsupported browser command type")
    if command_type in {"purchasing.approve", "purchasing.receive"}:
        try:
            order_id = uuid.UUID(str(payload["order_id"]))
        except (KeyError, ValueError, TypeError) as error:
            raise HTTPException(422, "command purchase order is invalid") from error
        order = await db.scalar(select(PurchaseOrder).where(
            PurchaseOrder.id == order_id, PurchaseOrder.tenant_id == actor.tenant_id,
        ).with_for_update())
        if not order:
            raise HTTPException(404, "purchase order not found")
        branches = [order.branch_id]
    else:
        keys = ("source_branch_id", "destination_branch_id") if command_type == "inventory.transfer" else ("branch_id",)
        try:
            branches = [uuid.UUID(str(payload[key])) for key in keys]
        except (KeyError, ValueError, TypeError) as error:
            raise HTTPException(422, "command branch scope is invalid") from error
    for branch_id in branches:
        branch = await db.scalar(select(Branch.id).where(
            Branch.id == branch_id, Branch.tenant_id == actor.tenant_id,
        ))
        if not branch:
            raise HTTPException(404, "branch not found")
        assert_branch_access(actor, branch_id)
        # Resource scope comes from the actual affected object, never a decoy
        # branch_id added by the browser to an order/transfer command.
        await authorize(db, actor, permission,
                        resource={"branch_id": str(branch_id)}, request=payload)
    if command_type == "sale.create":
        try:
            discount = Decimal(str(payload.get("discount", 0)))
            if not discount.is_finite():
                raise ValueError("non-finite discount")
        except (ValueError, InvalidOperation) as error:
            raise HTTPException(422, "invalid sale discount") from error
        if discount != 0:
            await authorize(db, actor, "sales.discount", request=payload)
        if await sale_has_price_override(db, actor.tenant_id, payload):
            await authorize(db, actor, "sales.price_override", request=payload)
