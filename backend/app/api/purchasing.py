import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize, has_permission
from app.core.security import CurrentActor, assert_branch_access, current_actor
from app.db.session import get_db
from app.models.catalog import Product
from app.models.purchasing import PurchaseOrder, PurchaseOrderLine, Supplier
from app.schemas.purchasing import (
    PurchaseOrderCancel,
    PurchaseOrderCreate,
    PurchaseOrderRollback,
    PurchaseReceive,
    SupplierCreate,
    SupplierInvoiceDraftCreate,
    SupplierInvoiceDraftUpdate,
    SupplierInvoiceItem,
    SupplierUpdate,
)
from app.services.audit import audit
from app.services.local_replication import (
    assert_local_branch_scope,
    edge_mode_enabled,
    enqueue_local_command,
)
from app.services.purchasing import (
    add_supplier_invoice_item,
    approve_purchase_order,
    cancel_purchase_order,
    create_purchase_order,
    draft_purchase_order_from_suggestions,
    parse_purchase_document,
    reorder_suggestions,
    reject_purchase_order,
    submit_purchase_order,
    create_supplier_return,
    void_supplier_return,
    list_supplier_returns,
    create_supplier_invoice_draft,
    generate_supplier_code,
    post_supplier_invoice,
    post_supplier_invoice_for_later_receipt,
    receive_purchase_order,
    remove_supplier,
    remove_supplier_invoice_item,
    rollback_unreceived_purchase_order,
    update_supplier,
    update_supplier_invoice_draft,
)

router = APIRouter(prefix="/purchasing", tags=["purchasing"])


async def can_open_locked_order(db: AsyncSession, actor: CurrentActor) -> bool:
    """Only actors holding the locked-PO capability may inspect a completed order."""
    return await has_permission(db, actor, "purchasing.locked.read")


async def assert_purchase_order_admin(db: AsyncSession, actor: CurrentActor) -> None:
    await authorize(db, actor, "purchasing.orders.rollback")


@router.post("/suppliers")
async def create_supplier(data: SupplierCreate, actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.supplier.manage")
    supplier = Supplier(tenant_id=actor.tenant_id,
                        code=await generate_supplier_code(db, actor.tenant_id),
                        **data.model_dump(exclude={"code"}))
    db.add(supplier)
    await db.flush()
    await audit(db, actor.tenant_id, "supplier.created", "supplier", str(supplier.id),
                {"name": supplier.name, "code": supplier.code}, str(actor.user_id))
    await db.commit()
    return {"id": str(supplier.id), "name": supplier.name, "code": supplier.code,
            "contact_name": supplier.contact_name, "phone": supplier.phone, "email": supplier.email,
            "payment_terms_days": supplier.payment_terms_days, "active": supplier.active}


@router.get("/suppliers")
async def list_suppliers(include_inactive: bool = False, actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.read")
    query = select(Supplier).where(Supplier.tenant_id == actor.tenant_id)
    if not include_inactive:
        query = query.where(Supplier.active.is_(True))
    suppliers = (await db.scalars(query.order_by(Supplier.name))).all()
    return [{"id": str(item.id), "name": item.name, "code": item.code,
             "contact_name": item.contact_name, "phone": item.phone, "email": item.email,
             "payment_terms_days": item.payment_terms_days, "active": item.active} for item in suppliers]


@router.patch("/suppliers/{supplier_id}")
async def edit_supplier(supplier_id: uuid.UUID, data: SupplierUpdate,
                        actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.supplier.manage", request=data.model_dump(mode="json", exclude_unset=True))
    try:
        supplier = await update_supplier(
            db, actor.tenant_id, supplier_id,
            data.model_dump(mode="json", exclude_unset=True), str(actor.user_id))
    except ValueError as error:
        raise HTTPException(404 if str(error) == "supplier not found" else 409, str(error)) from error
    await db.commit()
    return {"id": str(supplier.id), "name": supplier.name, "code": supplier.code,
            "contact_name": supplier.contact_name, "phone": supplier.phone, "email": supplier.email,
            "payment_terms_days": supplier.payment_terms_days, "active": supplier.active}


@router.delete("/suppliers/{supplier_id}")
async def delete_supplier(supplier_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    """Remove an unused supplier. Suppliers with history are deactivated instead."""
    await authorize(db, actor, "purchasing.supplier.manage")
    try:
        result = await remove_supplier(db, actor.tenant_id, supplier_id, str(actor.user_id))
    except ValueError as error:
        status = 404 if str(error) == "supplier not found" else 409
        raise HTTPException(status, str(error)) from error
    await db.commit()
    return result


@router.post("/orders")
async def create_order(data: PurchaseOrderCreate, actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.create", request=data.model_dump(mode="json"))
    assert_branch_access(actor, data.branch_id)
    branch_ids = [str(data.branch_id)]
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["purchase_order_id"] = str(uuid.uuid4())
        for line in payload["lines"]:
            line["purchase_order_line_id"] = str(uuid.uuid4())
    result = await create_purchase_order(db, actor.tenant_id, payload, str(actor.user_id),
                                         user_id=actor.user_id)
    if edge_mode_enabled() and not result.get("duplicate"):
        # The local service generated the final order number. Preserve it so
        # cloud and local receipts use the identical purchase-order reference.
        payload["order_number"] = result["order_number"]
        await enqueue_local_command(db, actor.tenant_id, "purchasing.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return result


@router.post("/orders/invoice-draft")
async def start_supplier_invoice(data: SupplierInvoiceDraftCreate,
                                 actor: CurrentActor = Depends(current_actor),
                                 db: AsyncSession = Depends(get_db)):
    """Start a supplier invoice PO before staff enter and check its item lines."""
    await authorize(db, actor, "purchasing.create", request=data.model_dump(mode="json"))
    assert_branch_access(actor, data.branch_id)
    branch_ids = [str(data.branch_id)]
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["purchase_order_id"] = str(uuid.uuid4())
    order = await create_supplier_invoice_draft(
        db, actor.tenant_id, payload, str(actor.user_id))
    if edge_mode_enabled():
        payload["order_number"] = order.order_number
        payload["supplier_invoice_number"] = order.supplier_invoice_number
        await enqueue_local_command(db, actor.tenant_id, "purchasing.invoice_draft.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"purchase_order_id": str(order.id), "order_number": order.order_number, "status": order.status}


@router.patch("/orders/{order_id}/invoice")
async def update_supplier_invoice(order_id: uuid.UUID, data: SupplierInvoiceDraftUpdate,
                                  actor: CurrentActor = Depends(current_actor),
                                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.create", request=data.model_dump(mode="json"))
    order = await db.get(PurchaseOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    branch_ids = [str(order.branch_id)]
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json", exclude_unset=True)
    updated = await update_supplier_invoice_draft(
        db, actor.tenant_id, order_id, payload, str(actor.user_id))
    if edge_mode_enabled():
        payload["order_id"] = str(order_id)
        await enqueue_local_command(db, actor.tenant_id, "purchasing.invoice_draft.update", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"purchase_order_id": str(updated.id), "status": updated.status,
            "supplier_invoice_number": updated.supplier_invoice_number,
            "delivery_note_number": updated.delivery_note_number,
            "supplier_invoice_total": str(updated.supplier_invoice_total)}


@router.post("/orders/{order_id}/invoice-lines")
async def add_supplier_invoice_line(order_id: uuid.UUID, data: SupplierInvoiceItem,
                                    actor: CurrentActor = Depends(current_actor),
                                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.create", request=data.model_dump(mode="json"))
    order = await db.get(PurchaseOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    if data.product_id is None:
        await authorize(db, actor, "catalog.product.create", request=data.model_dump(mode="json"))
    branch_ids = [str(order.branch_id)]
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["purchase_order_line_id"] = str(uuid.uuid4())
        if payload.get("product_id") is None:
            payload["created_product_id"] = str(uuid.uuid4())
    await add_supplier_invoice_item(
        db, actor.tenant_id, order_id, payload, str(actor.user_id))
    if edge_mode_enabled():
        payload["order_id"] = str(order_id)
        await enqueue_local_command(db, actor.tenant_id, "purchasing.invoice_draft.add_line", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return await get_order(order_id, actor, db)


@router.post("/orders/{order_id}/post-invoice")
async def post_invoice(order_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    # This combined route approves the invoice and receives all stock.  An
    # inventory clerk may receive an already posted invoice, but may not use
    # this shortcut to approve one.
    await assert_purchase_order_admin(db, actor)
    await authorize(db, actor, "purchasing.approve", request={"order_id": str(order_id)})
    await authorize(db, actor, "purchasing.receive", request={"order_id": str(order_id)})
    order = await db.get(PurchaseOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    branch_ids = [str(order.branch_id)]
    assert_local_branch_scope(branch_ids)
    result = await post_supplier_invoice(db, actor.tenant_id, order_id, str(actor.user_id))
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "purchasing.invoice_draft.post", actor.user_id,
                                    branch_ids, {"order_id": str(order_id)})
    await db.commit()
    return result


@router.post("/orders/{order_id}/post-for-receipt")
async def post_invoice_for_later_receipt(order_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                                         db: AsyncSession = Depends(get_db)):
    """Post a balanced invoice and wait for a later partial/full stock receipt."""
    await assert_purchase_order_admin(db, actor)
    await authorize(db, actor, "purchasing.approve", request={"order_id": str(order_id)})
    order = await db.get(PurchaseOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    branch_ids = [str(order.branch_id)]
    assert_local_branch_scope(branch_ids)
    result = await post_supplier_invoice_for_later_receipt(
        db, actor.tenant_id, order_id, str(actor.user_id))
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "purchasing.invoice_draft.post_for_receipt",
                                    actor.user_id, branch_ids, {"order_id": str(order_id)})
    await db.commit()
    return result


@router.post("/orders/{order_id}/rollback-to-draft")
async def rollback_posted_invoice(order_id: uuid.UUID, data: PurchaseOrderRollback,
                                  actor: CurrentActor = Depends(current_actor),
                                  db: AsyncSession = Depends(get_db)):
    """Admin-only correction for an approved invoice that has no receipt yet."""
    await assert_purchase_order_admin(db, actor)
    order = await db.get(PurchaseOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    result = await rollback_unreceived_purchase_order(
        db, actor.tenant_id, order_id, data.reason, str(actor.user_id))
    await db.commit()
    return result


@router.delete("/orders/{order_id}/invoice-lines/{line_id}")
async def remove_supplier_invoice_line(order_id: uuid.UUID, line_id: uuid.UUID,
                                       actor: CurrentActor = Depends(current_actor),
                                       db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.create", request={"order_id": str(order_id)})
    order = await db.get(PurchaseOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    branch_ids = [str(order.branch_id)]
    assert_local_branch_scope(branch_ids)
    await remove_supplier_invoice_item(db, actor.tenant_id, order_id, line_id, str(actor.user_id))
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "purchasing.invoice_draft.remove_line",
                                    actor.user_id, branch_ids,
                                    {"order_id": str(order_id), "line_id": str(line_id)})
    await db.commit()
    return await get_order(order_id, actor, db)


@router.post("/orders/{order_id}/approve")
async def approve_order(order_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.approve")
    order = await db.get(PurchaseOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    branch_ids = [str(order.branch_id)]
    assert_local_branch_scope(branch_ids)
    result = await approve_purchase_order(db, actor.tenant_id, order_id, str(actor.user_id),
                                          approver_user_id=actor.user_id)
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "purchasing.approve", actor.user_id,
                                    branch_ids, {"order_id": str(order_id)})
    await db.commit()
    return result


@router.post("/orders/{order_id}/submit")
async def submit_for_approval(order_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                              db: AsyncSession = Depends(get_db)):
    """Send a draft PO for approval (creator action)."""
    await authorize(db, actor, "purchasing.create")
    try:
        result = await submit_purchase_order(db, actor.tenant_id, order_id,
                                             actor.user_id, str(actor.user_id))
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


@router.post("/orders/{order_id}/reject")
async def reject_submitted_order(order_id: uuid.UUID, data: dict,
                                 actor: CurrentActor = Depends(current_actor),
                                 db: AsyncSession = Depends(get_db)):
    """Send a submitted PO back to draft with a recorded reason (approver action)."""
    await authorize(db, actor, "purchasing.approve", request=data)
    try:
        result = await reject_purchase_order(db, actor.tenant_id, order_id,
                                             (data.get("reason") or "").strip(),
                                             actor.user_id, str(actor.user_id))
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


@router.post("/parse-document")
async def parse_supplier_sheet(file: UploadFile = File(...),
                               actor: CurrentActor = Depends(current_actor),
                               db: AsyncSession = Depends(get_db)):
    """Parse an uploaded supplier sheet (xlsx/csv/pdf) into editable order lines.

    Nothing is created: the response is a set of suggested lines (matched to
    the catalogue where possible) that the buyer edits before submitting.
    """
    await authorize(db, actor, "purchasing.create")
    content_bytes = await file.read()
    if len(content_bytes) > 10 * 1024 * 1024:
        raise HTTPException(400, "that file is larger than 10MB")
    try:
        return await parse_purchase_document(db, actor.tenant_id, file.filename or "", content_bytes)
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught



@router.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: uuid.UUID, data: PurchaseOrderCancel,
                       actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    """Withdraw a draft order that will never be received (e.g. a mistaken
    draft or a stock-upload sheet uploaded twice). Draft-only on purpose."""
    await authorize(db, actor, "purchasing.approve", request={"order_id": str(order_id)})
    order = await db.get(PurchaseOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    assert_local_branch_scope([str(order.branch_id)])
    try:
        result = await cancel_purchase_order(db, actor.tenant_id, order_id,
                                             data.model_dump(mode="json"), str(actor.user_id))
    except ValueError as caught:
        await db.rollback()
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


@router.post("/orders/{order_id}/receive")
async def receive_order(order_id: uuid.UUID, data: PurchaseReceive,
                        actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.receive", request={"order_id": str(order_id)})
    order = await db.get(PurchaseOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    branch_ids = [str(order.branch_id)]
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    result = await receive_purchase_order(db, actor.tenant_id, order_id,
                                           payload, str(actor.user_id))
    if edge_mode_enabled():
        payload["order_id"] = str(order_id)
        await enqueue_local_command(db, actor.tenant_id, "purchasing.receive", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return result


@router.get("/orders/{order_id}")
async def get_order(order_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.read")
    order = await db.scalar(select(PurchaseOrder).where(PurchaseOrder.id == order_id,
                                                        PurchaseOrder.tenant_id == actor.tenant_id))
    if not order:
        raise HTTPException(404, "purchase order not found")
    assert_branch_access(actor, order.branch_id)
    if order.status == "received" and not await can_open_locked_order(db, actor):
        raise HTTPException(403, "received purchase orders are locked; only a company administrator can open them")
    lines = (await db.execute(select(PurchaseOrderLine, Product).join(
        Product, Product.id == PurchaseOrderLine.product_id).where(
        PurchaseOrderLine.purchase_order_id == order.id))).all()
    return {"id": str(order.id), "order_number": order.order_number, "branch_id": str(order.branch_id),
            "supplier_id": str(order.supplier_id), "status": order.status, "subtotal": str(order.subtotal),
            "supplier_invoice_number": order.supplier_invoice_number,
            "delivery_note_number": order.delivery_note_number,
            "supplier_invoice_total": str(order.supplier_invoice_total) if order.supplier_invoice_total is not None else None,
            "created_by_user_id": str(order.created_by_user_id) if order.created_by_user_id else None,
            "approved_by_user_id": str(order.approved_by_user_id) if order.approved_by_user_id else None,
            "submitted_at": order.submitted_at.isoformat() if order.submitted_at else None,
            "locked": order.status == "received", "locked_at": order.locked_at.isoformat() if order.locked_at else None,
            "lines": [{"id": str(line.id), "product_id": str(line.product_id),
                       "product_name": product.name, "manufacturer": product.manufacturer,
                       "stock_code": product.sku,
                       "ordered_quantity": str(line.ordered_quantity),
                       "received_quantity": str(line.received_quantity),
                       "unit_cost": str(line.unit_cost),
                       "selling_price": str(line.selling_price) if line.selling_price is not None else None,
                       "pricing_method": line.pricing_method,
                       "markup_value": str(line.markup_value) if line.markup_value is not None else None,
                       "batch_number": line.batch_number,
                       "expiry_date": line.expiry_date.isoformat() if line.expiry_date else None}
                      for line, product in lines]}


@router.get("/supplier-returns")
async def get_supplier_returns(limit: int = 100,
                               actor: CurrentActor = Depends(current_actor),
                               db: AsyncSession = Depends(get_db)):
    """Recent supplier returns (debit notes and cash refunds)."""
    await authorize(db, actor, "purchasing.read")
    return await list_supplier_returns(db, actor.tenant_id, limit)


@router.post("/supplier-returns")
async def post_supplier_return(data: dict,
                               actor: CurrentActor = Depends(current_actor),
                               db: AsyncSession = Depends(get_db)):
    """Return goods to a supplier; posts stock removal and the debit journal."""
    await authorize(db, actor, "purchasing.create", request=data)
    try:
        result = await create_supplier_return(db, actor.tenant_id, data,
                                              actor.user_id, str(actor.user_id))
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


@router.post("/supplier-returns/{return_id}/void")
async def cancel_supplier_return(return_id: uuid.UUID, data: dict,
                                 actor: CurrentActor = Depends(current_actor),
                                 db: AsyncSession = Depends(get_db)):
    """Void a supplier return: stock comes back, the journal reverses."""
    await authorize(db, actor, "purchasing.approve", request=data)
    try:
        result = await void_supplier_return(db, actor.tenant_id, return_id,
                                            (data.get("reason") or "").strip(), str(actor.user_id))
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


@router.get("/reorder-suggestions")
async def list_reorder_suggestions(branch_id: uuid.UUID,
                                   actor: CurrentActor = Depends(current_actor),
                                   db: AsyncSession = Depends(get_db)):
    """Products at or below reorder level with an order-up-to quantity."""
    await authorize(db, actor, "purchasing.read")
    assert_branch_access(actor, branch_id)
    return await reorder_suggestions(db, actor.tenant_id, branch_id)


@router.post("/reorder-suggestions/draft-po")
async def create_reorder_draft_po(data: dict,
                                  actor: CurrentActor = Depends(current_actor),
                                  db: AsyncSession = Depends(get_db)):
    """Raise a draft purchase order from accepted reorder suggestions."""
    await authorize(db, actor, "purchasing.create", request=data)
    try:
        result = await draft_purchase_order_from_suggestions(
            db, actor.tenant_id, data, str(actor.user_id))
    except ValueError as caught:
        raise HTTPException(400, str(caught)) from caught
    await db.commit()
    return result


@router.get("/orders")
async def list_orders(branch_id: uuid.UUID | None = None, status: str | None = None,
                      actor: CurrentActor = Depends(current_actor),
                      db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "purchasing.read")
    query = select(PurchaseOrder, Supplier).join(Supplier, Supplier.id == PurchaseOrder.supplier_id).where(
        PurchaseOrder.tenant_id == actor.tenant_id)
    if branch_id:
        assert_branch_access(actor, branch_id)
        query = query.where(PurchaseOrder.branch_id == branch_id)
    elif actor.branch_ids:
        query = query.where(PurchaseOrder.branch_id.in_(actor.branch_ids))
    if status:
        query = query.where(PurchaseOrder.status == status)
    if not await can_open_locked_order(db, actor):
        query = query.where(PurchaseOrder.status != "received")
    rows = (await db.execute(query.order_by(PurchaseOrder.created_at.desc()).limit(200))).all()
    return [{"id": str(order.id), "order_number": order.order_number, "branch_id": str(order.branch_id),
             "supplier_id": str(order.supplier_id), "supplier_name": supplier.name, "status": order.status,
             "subtotal": str(order.subtotal), "supplier_invoice_number": order.supplier_invoice_number,
             "delivery_note_number": order.delivery_note_number,
             "supplier_invoice_total": str(order.supplier_invoice_total) if order.supplier_invoice_total is not None else None,
             "created_by_user_id": str(order.created_by_user_id) if order.created_by_user_id else None,
             "submitted_at": order.submitted_at.isoformat() if order.submitted_at else None,
             "locked": order.status == "received", "locked_at": order.locked_at.isoformat() if order.locked_at else None,
             "created_at": order.created_at.isoformat()}
            for order, supplier in rows]
