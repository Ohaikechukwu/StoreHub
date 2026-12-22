"""Readable audit descriptions built from recorded facts and tenant-scoped names."""

import uuid
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounting import Account, JournalEntry, Payable, Receivable
from app.models.audit import AuditEvent
from app.models.catalog import Product
from app.models.organization import Branch, Employee, Tenant, TenantSettings
from app.models.purchasing import PurchaseOrder, Supplier
from app.models.sales import CashSession, Sale
from app.models.store import Customer
from app.models.user import User


ENTITY_NAMES = {
    "product": (Product, "name"), "customer": (Customer, "name"),
    "supplier": (Supplier, "name"), "branch": (Branch, "name"),
    "employee": (Employee, "name"), "purchase_order": (PurchaseOrder, "order_number"),
    "sale": (Sale, "receipt_number"), "cash_session": (CashSession, "session_number"),
    "account": (Account, "name"), "journal_entry": (JournalEntry, "description"),
    "payable": (Payable, "reference"), "receivable": (Receivable, "reference"),
}
VERBS = {
    "created": "created", "updated": "updated", "deleted": "deleted", "removed": "deleted",
    "deactivated": "deactivated", "activated": "activated", "approved": "approved",
    "rejected": "rejected", "cancelled": "cancelled", "posted": "posted",
    "opened": "opened", "closed": "closed", "auto_closed": "automatically closed",
    "received": "received", "paid": "recorded a payment for", "settled": "settled",
    "reversed": "reversed", "voided": "voided", "refunded": "refunded",
    "locked": "locked", "unlocked": "unlocked", "suspended": "suspended",
    "reactivated": "reactivated", "created_from_invoice": "created from an invoice",
    "service_area_changed": "changed the service area of", "status_changed": "changed the status of",
    "invoice_started": "started the supplier invoice for", "invoice_updated": "updated the supplier invoice for",
    "invoice_item_added": "added an invoice item to", "invoice_item_removed": "removed an invoice item from",
    "invoice_posted": "posted the supplier invoice for", "rolled_back_to_draft": "returned to draft",
    "permissions_updated": "changed permissions for", "role_changed": "changed the role of",
}
NAME_KEYS = ("name", "full_name", "product_name", "receipt_number", "session_number",
             "purchase_order_number", "order_number", "reference", "title")


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def _data(value):
    return value if isinstance(value, dict) else {}


def _recorded_name(event):
    # Deleted records may no longer exist. Their saved before image takes priority.
    images = (event.before_data, event.after_data) if event.action.endswith((".deleted", ".removed")) else (event.after_data, event.before_data)
    for image in images:
        for key in NAME_KEYS:
            value = _data(image).get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _changes(event):
    before, after = _data(event.before_data), _data(event.after_data)
    return [{"field": key, "before": before[key], "after": value}
            for key, value in after.items()
            if key in before and before[key] != value
            and not any(part in key.lower() for part in ("password", "secret", "token", "credential"))
            and not key.endswith("_id")][:12]


async def describe_audit_events(db: AsyncSession, events: list[AuditEvent], *, actors=None) -> dict:
    if not events:
        return {}
    tenant_ids = {event.tenant_id for event in events}
    if actors is None:
        actor_ids = {event.actor_id for event in events if event.actor_id}
        actors = {user.id: user for user in (await db.scalars(
            select(User).where(User.id.in_(actor_ids))
        )).all()} if actor_ids else {}
    zones = {row.tenant_id: row.timezone for row in (await db.scalars(
        select(TenantSettings).where(TenantSettings.tenant_id.in_(tenant_ids))
    )).all()}
    names, product_areas = {}, {}
    # Batch lookups by entity kind; never query a record outside these tenants
    # or use a record from one tenant to describe an event from another.
    for kind, (model, attribute) in ENTITY_NAMES.items():
        ids = {_uuid(event.entity_id) for event in events if event.entity_type == kind}
        ids.discard(None)
        if not ids:
            continue
        rows = (await db.scalars(select(model).where(
            model.id.in_(ids), model.tenant_id.in_(tenant_ids),
        ))).all()
        for row in rows:
            key = (row.tenant_id, kind, row.id)
            names[key] = getattr(row, attribute)
            if kind == "product":
                product_areas[key] = row.service_area
    tenants = (await db.scalars(select(Tenant).where(Tenant.id.in_(tenant_ids)))).all()
    for tenant in tenants:
        names[(tenant.id, "tenant", tenant.id)] = tenant.name

    result = {}
    for event in events:
        user = actors.get(event.actor_id)
        actor = {"id": str(user.id), "name": user.full_name or user.email,
                 "email": user.email, "source": "audit"} if user else None
        if not event.actor_id and (event.device_id or "").startswith("system:"):
            actor = {"id": None, "name": "System automation", "email": None, "source": "system"}
        actor_name = actor["name"] if actor else ("A former user" if event.actor_id else "An unrecorded actor")
        key = (event.tenant_id, event.entity_type, _uuid(event.entity_id))
        name = _recorded_name(event) or names.get(key)
        before, after = _data(event.before_data), _data(event.after_data)
        kind = event.entity_type.replace("_", " ")
        area = after.get("service_area") or before.get("service_area") or product_areas.get(key)
        if event.entity_type == "product" and area == "pharmacy":
            kind = "drug"
        subject = f'the {kind} “{name}”' if name else f"the {kind} (record {event.entity_id})"
        suffix = event.action.partition(".")[2] or event.action
        verb = VERBS.get(suffix)
        if suffix == "updated" and isinstance(before.get("active"), bool) and isinstance(after.get("active"), bool):
            if before["active"] != after["active"]:
                verb = "reactivated" if after["active"] else "deactivated"
        if event.action == "product.imported" and isinstance(after.get("created"), int):
            description = f"{actor_name} imported {after['created']} products into the catalogue"
        elif event.action == "platform.stock_zeroed" and isinstance(after.get("products_affected"), int):
            description = (f"{actor_name} zeroed the stock of {after['products_affected']} "
                           f"products (value {after.get('total_value', '0')})")
        elif verb:
            description = f"{actor_name} {verb} {subject}"
        else:
            description = f"{actor_name} performed “{event.action.replace('_', ' ').replace('.', ': ')}” on {subject}"
        try:
            zone = ZoneInfo(zones.get(event.tenant_id) or "Africa/Lagos")
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("Africa/Lagos")
        instant = event.created_at
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        local = instant.astimezone(zone)
        clock = f"{local.hour % 12 or 12}:{local.minute:02d} {'am' if local.hour < 12 else 'pm'}"
        date = f"{local.day} {local.strftime('%B %Y')}"
        result[event.id] = {
            "actor": actor, "entity_name": name, "description": description,
            "summary": f"{description} at {clock} on {date}.",
            "time_zone": zone.key, "occurred_at": local.isoformat(),
            "created_at": instant.isoformat(), "changes": _changes(event),
        }
    return result
