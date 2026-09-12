import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounting import JournalEntry, JournalLine, Payable
from app.models.catalog import Product, ProductPriceHistory
from app.models.organization import Branch
from app.models.purchasing import PurchaseOrder, PurchaseOrderLine, Supplier
from app.services import product_category
from app.services.accounting import account
from app.services.audit import audit
from app.services.catalog import supplied_or_generated_sku
from app.services.common import money
from app.services.inventory import adjust_stock


async def generate_supplier_code(db: AsyncSession, tenant_id: uuid.UUID) -> str:
    """Return a collision-safe, tenant-scoped supplier code."""
    for _ in range(8):
        code = f"SUP-{uuid.uuid4().hex[:12].upper()}"
        exists = await db.scalar(select(Supplier.id).where(
            Supplier.tenant_id == tenant_id, Supplier.code == code))
        if not exists:
            return code
    raise RuntimeError("could not generate a unique supplier code")


async def assert_supplier_invoice_reference_available(db: AsyncSession, tenant_id: uuid.UUID,
                                                      supplier_id: uuid.UUID, reference: str | None,
                                                      exclude_order_id: uuid.UUID | None = None) -> None:
    """Keep one supplier invoice from becoming two stock/payable postings."""
    value = (reference or "").strip()
    if not value:
        return
    query = select(PurchaseOrder.id).where(
        PurchaseOrder.tenant_id == tenant_id,
        PurchaseOrder.supplier_id == supplier_id,
        func.lower(PurchaseOrder.supplier_invoice_number) == value.lower(),
    )
    if exclude_order_id:
        query = query.where(PurchaseOrder.id != exclude_order_id)
    if await db.scalar(query.limit(1)):
        raise ValueError("this supplier invoice number is already recorded")


async def create_purchase_order(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any],
                                device_id: str):
    requested_order_id = payload.get("purchase_order_id")
    if requested_order_id:
        existing_order = await db.get(PurchaseOrder, uuid.UUID(str(requested_order_id)))
        if existing_order:
            if existing_order.tenant_id != tenant_id:
                raise ValueError("purchase order id belongs to a different tenant")
            return {"purchase_order_id": str(existing_order.id), "order_number": existing_order.order_number,
                    "status": existing_order.status, "subtotal": str(existing_order.subtotal),
                    "duplicate": True}
    branch_id = uuid.UUID(str(payload["branch_id"]))
    supplier_id = uuid.UUID(str(payload["supplier_id"]))
    lines = payload.get("lines", [])
    if not lines:
        raise ValueError("a purchase order requires at least one line")
    branch = await db.scalar(select(Branch).where(Branch.id == branch_id,
                                                   Branch.tenant_id == tenant_id))
    supplier = await db.scalar(select(Supplier).where(
        Supplier.id == supplier_id, Supplier.tenant_id == tenant_id))
    if not branch or not branch.active or not supplier:
        raise ValueError("branch or supplier is not available")
    if not supplier.active:
        raise ValueError("supplier is inactive; contact an administrator for clarification")
    await assert_supplier_invoice_reference_available(
        db, tenant_id, supplier_id, payload.get("supplier_invoice_number"))
    order_kwargs = {
        "tenant_id": tenant_id, "branch_id": branch_id, "supplier_id": supplier_id,
        "order_number": payload.get("order_number") or f"PO-{str(uuid.uuid4())[:12].upper()}",
        "supplier_invoice_number": payload.get("supplier_invoice_number") or None,
        "delivery_note_number": (payload.get("delivery_note_number") or "").strip() or None,
        "supplier_invoice_total": money(payload["supplier_invoice_total"])
        if payload.get("supplier_invoice_total") is not None else None,
        "notes": payload.get("notes"), "subtotal": 0,
    }
    if requested_order_id:
        order_kwargs["id"] = uuid.UUID(str(requested_order_id))
    order = PurchaseOrder(**order_kwargs)
    db.add(order)
    await db.flush()
    subtotal = Decimal(0)
    for raw in lines:
        product_id = uuid.UUID(str(raw["product_id"]))
        product = await db.scalar(select(Product).where(
            Product.id == product_id, Product.tenant_id == tenant_id, Product.active.is_(True)))
        quantity = Decimal(str(raw["quantity"]))
        unit_cost = money(raw["unit_cost"])
        if not product or quantity <= 0 or unit_cost < 0:
            raise ValueError("invalid purchase order line")
        subtotal += unit_cost * quantity
        line_kwargs = {"purchase_order_id": order.id, "product_id": product_id,
                       "ordered_quantity": quantity, "unit_cost": unit_cost,
                       "received_quantity": 0}
        if raw.get("purchase_order_line_id"):
            line_kwargs["id"] = uuid.UUID(str(raw["purchase_order_line_id"]))
        db.add(PurchaseOrderLine(**line_kwargs))
    order.subtotal = subtotal
    await audit(db, tenant_id, "purchase_order.created", "purchase_order", str(order.id), {
        "order_number": order.order_number, "supplier_id": str(supplier_id),
        "subtotal": str(subtotal),
    }, device_id)
    return {"purchase_order_id": str(order.id), "order_number": order.order_number,
            "status": order.status, "subtotal": str(subtotal)}


async def update_supplier(db: AsyncSession, tenant_id: uuid.UUID, supplier_id: uuid.UUID,
                          payload: dict[str, Any], device_id: str):
    supplier = await db.scalar(select(Supplier).where(
        Supplier.id == supplier_id, Supplier.tenant_id == tenant_id).with_for_update())
    if not supplier:
        raise ValueError("supplier not found")
    if "code" in payload:
        code = (payload["code"] or "").strip()
        if not code:
            raise ValueError("supplier code is required")
        duplicate = await db.scalar(select(Supplier.id).where(
            Supplier.tenant_id == tenant_id, Supplier.code == code, Supplier.id != supplier.id))
        if duplicate:
            raise ValueError("supplier code already exists")
    before = {field: getattr(supplier, field) for field in (
        "name", "code", "contact_name", "phone", "email", "payment_terms_days", "active")}
    for field in ("name", "code", "contact_name", "phone", "email", "payment_terms_days", "active"):
        if field in payload:
            value = payload[field]
            setattr(supplier, field, value.strip() if isinstance(value, str) else value)
    await audit(db, tenant_id, "supplier.updated", "supplier", str(supplier.id), {
        "name": supplier.name, "code": supplier.code, "active": supplier.active,
    }, device_id, before=before)
    return supplier


async def remove_supplier(db: AsyncSession, tenant_id: uuid.UUID, supplier_id: uuid.UUID,
                          device_id: str) -> dict[str, str]:
    """Permanently remove an unused supplier while preserving financial history."""
    supplier = await db.scalar(select(Supplier).where(
        Supplier.id == supplier_id, Supplier.tenant_id == tenant_id).with_for_update())
    if not supplier:
        raise ValueError("supplier not found")
    references = (
        await db.scalar(select(PurchaseOrder.id).where(
            PurchaseOrder.tenant_id == tenant_id, PurchaseOrder.supplier_id == supplier.id).limit(1)),
        await db.scalar(select(Payable.id).where(
            Payable.tenant_id == tenant_id, Payable.supplier_id == supplier.id).limit(1)),
    )
    if any(references):
        raise ValueError("supplier has purchase or payable history and cannot be removed; deactivate it instead")
    before = {
        "name": supplier.name, "code": supplier.code, "contact_name": supplier.contact_name,
        "phone": supplier.phone, "email": supplier.email,
        "payment_terms_days": supplier.payment_terms_days, "active": supplier.active,
    }
    await db.delete(supplier)
    await audit(db, tenant_id, "supplier.removed", "supplier", str(supplier_id), None,
                device_id, before=before)
    return {"id": str(supplier_id), "status": "removed"}


async def create_supplier_invoice_draft(db: AsyncSession, tenant_id: uuid.UUID,
                                        payload: dict[str, Any], device_id: str):
    """Start a PO from a physical supplier invoice before any stock is posted."""
    requested_order_id = payload.get("purchase_order_id")
    if requested_order_id:
        existing_order = await db.get(PurchaseOrder, uuid.UUID(str(requested_order_id)))
        if existing_order:
            if existing_order.tenant_id != tenant_id:
                raise ValueError("purchase order id belongs to a different tenant")
            return existing_order
    branch_id = uuid.UUID(str(payload["branch_id"]))
    supplier_id = uuid.UUID(str(payload["supplier_id"]))
    branch = await db.scalar(select(Branch).where(Branch.id == branch_id,
                                                   Branch.tenant_id == tenant_id))
    supplier = await db.scalar(select(Supplier).where(
        Supplier.id == supplier_id, Supplier.tenant_id == tenant_id))
    if not branch or not branch.active or not supplier:
        raise ValueError("branch or supplier is not available")
    if not supplier.active:
        raise ValueError("supplier is inactive; contact an administrator for clarification")
    supplied_reference = (payload.get("supplier_invoice_number") or "").strip()
    await assert_supplier_invoice_reference_available(db, tenant_id, supplier_id, supplied_reference)
    supplier_key = "".join(character for character in supplier.code.upper() if character.isalnum())[:12] or "SUPPLIER"
    generated_reference = (
        f"SIN-{supplier_key}-{datetime.now(timezone.utc):%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
    )
    order_kwargs = {
        "tenant_id": tenant_id, "branch_id": branch_id, "supplier_id": supplier_id,
        "order_number": payload.get("order_number") or f"PO-{str(uuid.uuid4())[:12].upper()}",
        "supplier_invoice_number": supplied_reference or generated_reference,
        "delivery_note_number": (payload.get("delivery_note_number") or "").strip() or None,
        "supplier_invoice_total": money(payload["supplier_invoice_total"]),
        "notes": payload.get("notes") or None, "subtotal": 0, "status": "draft",
    }
    if requested_order_id:
        order_kwargs["id"] = uuid.UUID(str(requested_order_id))
    order = PurchaseOrder(**order_kwargs)
    db.add(order)
    await db.flush()
    await audit(db, tenant_id, "purchase_order.invoice_started", "purchase_order", str(order.id), {
        "order_number": order.order_number,
        "supplier_id": str(supplier_id),
        "supplier_invoice_number": order.supplier_invoice_number,
        "supplier_invoice_reference_generated": not bool(supplied_reference),
        "supplier_invoice_total": str(order.supplier_invoice_total),
    }, device_id)
    return order


async def add_supplier_invoice_item(db: AsyncSession, tenant_id: uuid.UUID, order_id: uuid.UUID,
                                    payload: dict[str, Any], device_id: str):
    """Add one checked item to a draft invoice, creating its product master when needed."""
    order = await db.scalar(select(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.tenant_id == tenant_id))
    if not order:
        raise ValueError("purchase order not found")
    if order.status != "draft":
        raise ValueError("items can be entered only while the supplier invoice is a draft")
    requested_line_id = payload.get("purchase_order_line_id")
    if requested_line_id:
        existing_line = await db.get(PurchaseOrderLine, uuid.UUID(str(requested_line_id)))
        if existing_line:
            if existing_line.purchase_order_id != order.id:
                raise ValueError("purchase order line id belongs to a different order")
            return order
    if payload.get("expiry_date") and not payload.get("batch_number"):
        raise ValueError("batch number is required when an expiry date is supplied")
    if payload.get("expiry_date"):
        candidate_expiry = payload["expiry_date"]
        candidate_expiry = candidate_expiry if isinstance(candidate_expiry, date) else date.fromisoformat(str(candidate_expiry))
        if candidate_expiry < date.today():
            raise ValueError("supplier invoice cannot contain already-expired stock")
    pricing_method = payload.get("pricing_method", "multiplier")
    unit_cost_for_price = money(payload["unit_cost"])
    markup_raw = payload.get("markup_value")
    markup_value = Decimal(str(markup_raw)) if markup_raw is not None else None
    if pricing_method == "manual":
        # Sync/edge payloads skip Pydantic validation, so enforce this here
        # rather than letting a missing key surface as a KeyError (500).
        manual_price = payload.get("selling_price")
        if manual_price is None or str(manual_price).strip() == "":
            raise ValueError("a selling price is required when entering the price directly")
        selling_price = money(manual_price)
    elif pricing_method == "multiplier":
        if markup_value is None:
            raise ValueError("price multiplier is required")
        if markup_value <= 0:
            raise ValueError("price multiplier must be greater than zero")
        selling_price = money(unit_cost_for_price * markup_value)
    elif pricing_method == "markup_rate":
        if markup_value is None:
            raise ValueError("markup rate is required")
        selling_price = money(unit_cost_for_price * (Decimal(1) + markup_value))
    else:
        raise ValueError("unsupported pricing method")

    product = None
    if payload.get("product_id"):
        product = await db.scalar(select(Product).where(
            Product.id == uuid.UUID(str(payload["product_id"])),
            Product.tenant_id == tenant_id,
            Product.active.is_(True),
        ))
        if not product:
            raise ValueError("selected product is not available")
    else:
        stock_code = supplied_or_generated_sku(payload.get("stock_code"), payload["name"])
        existing = await db.scalar(select(Product).where(
            Product.tenant_id == tenant_id, Product.sku == stock_code))
        if existing:
            raise ValueError("stock code already belongs to another item; select that product instead")
        barcode = (payload.get("barcode") or "").strip()
        if barcode and await db.scalar(select(Product.id).where(
            Product.tenant_id == tenant_id, Product.barcode == barcode)):
            raise ValueError("barcode already belongs to another item; select that product instead")
        # Inline invoice creation joins the tenant's category register like
        # every other product path, so the dropdown vocabulary stays the one
        # source of truth (an invoice line must never mint a divergent name).
        category = await product_category.get_or_create_category(
            db, tenant_id, (payload.get("category") or "general").strip() or "general")
        product_kwargs = {
            "tenant_id": tenant_id,
            "sku": stock_code,
            "barcode": (payload.get("barcode") or "").strip() or None,
            "name": payload["name"].strip(),
            "manufacturer": (payload.get("manufacturer") or "").strip() or None,
            "generic_name": (payload.get("generic_name") or "").strip() or None,
            "strength": (payload.get("strength") or "").strip() or None,
            "dosage_form": (payload.get("dosage_form") or "").strip() or None,
            "pack_description": (payload.get("pack_description") or "").strip() or None,
            "category": category.name,
            "unit": (payload.get("unit") or "unit").strip() or "unit",
            "purchase_unit": (payload.get("purchase_unit") or "").strip() or None,
            "purchase_unit_quantity": payload.get("purchase_unit_quantity"),
            "selling_price": selling_price,
            "cost_price": unit_cost_for_price,
            "pricing_method": pricing_method,
            "markup_value": markup_value,
            "reorder_level": payload.get("reorder_level", 0),
            "controlled": bool(payload.get("controlled", False)),
            "active": True,
            "pos_enabled": False,
        }
        if payload.get("created_product_id"):
            product_kwargs["id"] = uuid.UUID(str(payload["created_product_id"]))
        product = Product(**product_kwargs)
        db.add(product)
        await db.flush()
        db.add(ProductPriceHistory(
            tenant_id=tenant_id, product_id=product.id,
            selling_price=selling_price, cost_price=unit_cost_for_price,
            reason=f"Supplier invoice {order.supplier_invoice_number}",
            source_type="purchase_invoice", changed_by_user_id=None,
        ))
        await audit(db, tenant_id, "product.created_from_invoice", "product", str(product.id), {
            "stock_code": product.sku, "name": product.name, "manufacturer": product.manufacturer,
            "order_number": order.order_number,
        }, device_id)

    if payload.get("product_id") and payload.get("manufacturer") and product.manufacturer != payload["manufacturer"].strip():
        raise ValueError("manufacturer does not match the selected product")

    quantity = Decimal(str(payload["quantity"]))
    unit_cost = unit_cost_for_price
    expiry_value = payload.get("expiry_date")
    if isinstance(expiry_value, str):
        expiry_value = date.fromisoformat(expiry_value)
    line_kwargs = {
        "purchase_order_id": order.id, "product_id": product.id,
        "ordered_quantity": quantity, "received_quantity": 0, "unit_cost": unit_cost,
        "selling_price": selling_price, "pricing_method": pricing_method,
        "markup_value": markup_value,
        "batch_number": (payload.get("batch_number") or "").strip() or None,
        "expiry_date": expiry_value,
    }
    if requested_line_id:
        line_kwargs["id"] = uuid.UUID(str(requested_line_id))
    line = PurchaseOrderLine(**line_kwargs)
    db.add(line)
    await db.flush()
    order.subtotal = money(order.subtotal) + money(quantity * unit_cost)
    await audit(db, tenant_id, "purchase_order.invoice_item_added", "purchase_order", str(order.id), {
        "line_id": str(line.id), "product_id": str(product.id), "stock_code": product.sku,
        "quantity": str(quantity), "unit_cost": str(unit_cost),
        "line_total": str(money(quantity * unit_cost)), "subtotal": str(order.subtotal),
    }, device_id)
    return order


async def update_supplier_invoice_draft(db: AsyncSession, tenant_id: uuid.UUID, order_id: uuid.UUID,
                                        payload: dict[str, Any], device_id: str):
    order = await db.scalar(select(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.tenant_id == tenant_id))
    if not order:
        raise ValueError("purchase order not found")
    if order.status != "draft":
        raise ValueError("only a draft supplier invoice can be updated")
    if payload.get("supplier_invoice_number") is not None:
        supplied_reference = payload["supplier_invoice_number"].strip()
        await assert_supplier_invoice_reference_available(
            db, tenant_id, order.supplier_id, supplied_reference, order.id)
        order.supplier_invoice_number = supplied_reference
    if payload.get("supplier_invoice_total") is not None:
        order.supplier_invoice_total = money(payload["supplier_invoice_total"])
    if payload.get("delivery_note_number") is not None:
        order.delivery_note_number = payload["delivery_note_number"].strip() or None
    if payload.get("notes") is not None:
        order.notes = payload["notes"] or None
    await audit(db, tenant_id, "purchase_order.invoice_updated", "purchase_order", str(order.id), {
        "order_number": order.order_number,
        "supplier_invoice_number": order.supplier_invoice_number,
        "delivery_note_number": order.delivery_note_number,
        "supplier_invoice_total": str(order.supplier_invoice_total),
    }, device_id)
    return order


async def remove_supplier_invoice_item(db: AsyncSession, tenant_id: uuid.UUID, order_id: uuid.UUID,
                                       line_id: uuid.UUID, device_id: str):
    order = await db.scalar(select(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.tenant_id == tenant_id))
    if not order:
        raise ValueError("purchase order not found")
    if order.status != "draft":
        raise ValueError("items can be removed only while the supplier invoice is a draft")
    line = await db.scalar(select(PurchaseOrderLine).where(
        PurchaseOrderLine.id == line_id, PurchaseOrderLine.purchase_order_id == order.id))
    if not line:
        raise ValueError("invoice item not found")
    line_total = money(line.ordered_quantity * line.unit_cost)
    await db.delete(line)
    order.subtotal = money(order.subtotal) - line_total
    await audit(db, tenant_id, "purchase_order.invoice_item_removed", "purchase_order", str(order.id), {
        "line_id": str(line_id), "line_total": str(line_total), "subtotal": str(order.subtotal),
    }, device_id)
    return order


async def post_supplier_invoice(db: AsyncSession, tenant_id: uuid.UUID, order_id: uuid.UUID,
                                device_id: str):
    """Balance and post a checked invoice, moving every line into stock atomically."""
    order = await db.scalar(select(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.tenant_id == tenant_id))
    if not order:
        raise ValueError("purchase order not found")
    if order.status != "draft":
        raise ValueError("only a draft supplier invoice can be posted")
    lines = (await db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.purchase_order_id == order.id))).all()
    if not lines:
        raise ValueError("add at least one confirmed item before posting this invoice")
    if order.supplier_invoice_total is None:
        raise ValueError("supplier invoice total is required before posting")
    subtotal = money(sum((line.ordered_quantity * line.unit_cost for line in lines), Decimal(0)))
    order.subtotal = subtotal
    if subtotal != money(order.supplier_invoice_total):
        difference = money(order.supplier_invoice_total) - subtotal
        raise ValueError(f"supplier invoice does not balance: difference={difference}")
    order.status = "approved"
    receipt = await receive_purchase_order(db, tenant_id, order.id, {"lines": [
        {"line_id": str(line.id), "quantity": str(line.ordered_quantity),
         "batch_number": line.batch_number,
         "expiry_date": line.expiry_date.isoformat() if line.expiry_date else None}
        for line in lines
    ]}, device_id)
    await audit(db, tenant_id, "purchase_order.invoice_posted", "purchase_order", str(order.id), {
        "order_number": order.order_number, "invoice_total": str(order.supplier_invoice_total),
        "subtotal": str(subtotal),
    }, device_id)
    return receipt


async def post_supplier_invoice_for_later_receipt(db: AsyncSession, tenant_id: uuid.UUID,
                                                  order_id: uuid.UUID, device_id: str):
    """Lock a balanced supplier invoice without increasing branch stock.

    This records that the invoice was checked and approved while leaving the
    physical receipt to an inventory user.  ``receive_purchase_order`` later
    records a partial or full quantity and creates the financial entry only
    for stock actually received.
    """
    order = await db.scalar(select(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.tenant_id == tenant_id))
    if not order:
        raise ValueError("purchase order not found")
    if order.status != "draft":
        raise ValueError("only a draft supplier invoice can be posted")
    lines = (await db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.purchase_order_id == order.id))).all()
    if not lines:
        raise ValueError("add at least one confirmed item before posting this invoice")
    if order.supplier_invoice_total is None:
        raise ValueError("supplier invoice total is required before posting")
    subtotal = money(sum((line.ordered_quantity * line.unit_cost for line in lines), Decimal(0)))
    order.subtotal = subtotal
    if subtotal != money(order.supplier_invoice_total):
        difference = money(order.supplier_invoice_total) - subtotal
        raise ValueError(f"supplier invoice does not balance: difference={difference}")
    order.status = "approved"
    await audit(db, tenant_id, "purchase_order.invoice_posted_for_receipt", "purchase_order", str(order.id), {
        "order_number": order.order_number, "invoice_total": str(order.supplier_invoice_total),
        "subtotal": str(subtotal), "status": order.status,
        "inventory_received": False,
    }, device_id)
    return {"purchase_order_id": str(order.id), "status": order.status,
            "received_total": "0", "inventory_received": False}


async def rollback_unreceived_purchase_order(db: AsyncSession, tenant_id: uuid.UUID,
                                             order_id: uuid.UUID, reason: str,
                                             device_id: str):
    """Return an approved-but-unreceived supplier invoice to editable draft.

    A partial/full receipt has already affected inventory and accounting, so
    it requires a proper reversal rather than silently changing history.
    """
    order = await db.scalar(select(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.tenant_id == tenant_id).with_for_update())
    if not order:
        raise ValueError("purchase order not found")
    if order.status != "approved":
        raise ValueError("only an approved invoice with no stock received can be rolled back")
    lines = (await db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.purchase_order_id == order.id))).all()
    if any(Decimal(line.received_quantity or 0) > 0 for line in lines):
        raise ValueError("a received purchase order cannot be rolled back; reverse its receipt instead")
    before = {"status": order.status, "locked_at": order.locked_at.isoformat() if order.locked_at else None}
    order.status = "draft"
    order.locked_at = None
    await audit(db, tenant_id, "purchase_order.rolled_back_to_draft", "purchase_order", str(order.id), {
        "order_number": order.order_number, "status": order.status,
    }, device_id, before=before, reason=reason)
    return {"purchase_order_id": str(order.id), "status": order.status}


async def approve_purchase_order(db: AsyncSession, tenant_id: uuid.UUID, order_id: uuid.UUID,
                                 device_id: str):
    order = await db.scalar(select(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.tenant_id == tenant_id))
    if not order:
        raise ValueError("purchase order not found")
    if order.status != "draft":
        raise ValueError(f"cannot approve purchase order in {order.status} status")
    if order.supplier_invoice_total is not None and money(order.subtotal) != money(order.supplier_invoice_total):
        difference = money(order.supplier_invoice_total) - money(order.subtotal)
        raise ValueError(f"supplier invoice does not balance: difference={difference}")
    order.status = "approved"
    await audit(db, tenant_id, "purchase_order.approved", "purchase_order", str(order.id),
                {"order_number": order.order_number}, device_id)
    return {"purchase_order_id": str(order.id), "status": order.status}


async def receive_purchase_order(db: AsyncSession, tenant_id: uuid.UUID, order_id: uuid.UUID,
                                 payload: dict[str, Any], device_id: str):
    # The order row lock serializes concurrent receipts, so the outstanding
    # quantity check below cannot be defeated by two simultaneous requests.
    order = await db.scalar(select(PurchaseOrder).where(
        PurchaseOrder.id == order_id, PurchaseOrder.tenant_id == tenant_id).with_for_update())
    if not order or order.status not in {"approved", "partially_received"}:
        raise ValueError("purchase order is not available for receiving")
    supplier = await db.scalar(select(Supplier).where(
        Supplier.id == order.supplier_id, Supplier.tenant_id == tenant_id))
    lines = (await db.scalars(select(PurchaseOrderLine).where(
        PurchaseOrderLine.purchase_order_id == order.id))).all()
    by_id = {str(line.id): line for line in lines}
    received_total = Decimal(0)
    for raw in payload.get("lines", []):
        line = by_id.get(str(raw["line_id"]))
        quantity = Decimal(str(raw["quantity"]))
        if not line or quantity <= 0 or line.received_quantity + quantity > line.ordered_quantity:
            raise ValueError("received quantity exceeds outstanding purchase order quantity")
        if raw.get("expiry_date") and not raw.get("batch_number"):
            raise ValueError("batch number is required when an expiry date is supplied")
        if raw.get("expiry_date"):
            received_expiry = raw["expiry_date"]
            received_expiry = received_expiry if isinstance(received_expiry, date) else date.fromisoformat(str(received_expiry))
            if received_expiry < date.today():
                raise ValueError("cannot receive already-expired stock")
        await adjust_stock(db, tenant_id, {
            "branch_id": str(order.branch_id), "product_id": str(line.product_id),
            "quantity": str(quantity), "movement_type": "purchase_receive",
            "batch_number": raw.get("batch_number"), "expiry_date": raw.get("expiry_date"),
            "unit_cost": str(line.unit_cost), "reason": order.order_number,
        }, device_id, "purchase_order", order.id)
        product = await db.scalar(select(Product).where(
            Product.id == line.product_id, Product.tenant_id == tenant_id))
        if product:
            old_selling_price, old_cost_price = product.selling_price, product.cost_price
            product.cost_price = line.unit_cost
            # Draft PO pricing remains pending; it becomes the active POS price
            # only once this stock receipt is posted.
            if line.selling_price is not None:
                product.selling_price = line.selling_price
            if line.pricing_method:
                product.pricing_method = line.pricing_method
            # A direct price supersedes a prior markup rule.  Leaving the old
            # value in place would make the product appear markup-priced even
            # though its active selling price was entered manually.
            if line.pricing_method == "manual":
                product.markup_value = None
            elif line.markup_value is not None:
                product.markup_value = line.markup_value
            # An imported catalogue record does not become sellable merely by
            # appearing on a draft PO. Receipt confirms stock and promotes it
            # to POS availability.
            product.pos_enabled = True
            if product.selling_price != old_selling_price or product.cost_price != old_cost_price:
                db.add(ProductPriceHistory(
                    tenant_id=tenant_id, product_id=product.id,
                    selling_price=product.selling_price, cost_price=product.cost_price,
                    reason=f"PO receipt {order.order_number}", source_type="purchase_receipt",
                    changed_by_user_id=None,
                ))
        line.received_quantity += quantity
        # Quantize per line so the journal and payable carry exact 2-dp values
        # in every dialect instead of relying on database column rounding.
        received_total += money(quantity * line.unit_cost)
    if received_total <= 0:
        raise ValueError("a receipt requires at least one positive line")
    order.status = "received" if all(line.received_quantity >= line.ordered_quantity
                                      for line in lines) else "partially_received"
    if order.status == "received":
        # A completed supplier invoice is a financial and stock record. It is
        # deliberately immutable after this point; corrections need a future
        # reversal workflow rather than editing historical movements.
        order.locked_at = datetime.now(timezone.utc)
    inventory = await account(db, tenant_id, "1200", "Inventory asset", "asset")
    payable = await account(db, tenant_id, "2000", "Accounts payable", "liability")
    journal = JournalEntry(tenant_id=tenant_id, reference_type="purchase_receive",
                           reference_id=order.id,
                           description=f"Receipt for {order.order_number}")
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=inventory.id,
                       debit=received_total, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=payable.id,
                       debit=0, credit=received_total))
    receipt_reference = f"{order.supplier_invoice_number or order.order_number}-RCPT-{journal.id.hex[:8].upper()}"
    due_date = date.today()
    if supplier and supplier.payment_terms_days:
        from datetime import timedelta
        due_date = due_date + timedelta(days=int(supplier.payment_terms_days))
    db.add(Payable(
        tenant_id=tenant_id, supplier_id=order.supplier_id, branch_id=order.branch_id,
        reference=receipt_reference, description=f"Received stock for {order.order_number}",
        amount=received_total, paid_amount=0, status="open", due_date=due_date,
        source_type="purchase_receive",
        source_id=order.id, source_journal_entry_id=journal.id,
    ))
    await audit(db, tenant_id, "purchase_order.received", "purchase_order", str(order.id), {
        "order_number": order.order_number, "received_total": str(received_total),
        "status": order.status,
    }, device_id)
    if order.status == "received":
        await audit(db, tenant_id, "purchase_order.locked", "purchase_order", str(order.id), {
            "order_number": order.order_number,
            "reason": "fully_received",
            "locked_at": order.locked_at.isoformat(),
        }, device_id)
    return {"purchase_order_id": str(order.id), "status": order.status,
            "received_total": str(received_total)}
