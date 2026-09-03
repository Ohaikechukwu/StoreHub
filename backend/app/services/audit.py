"""Audit-log application service."""

import uuid
from typing import Any

from sqlalchemy import func, select

from app.core.request_context import current_audit_actor
from app.models.audit import AuditEvent
from app.models.edge import EdgeReplicationCheckpoint, EdgeReplicationOutbox, StoreNode
from app.models.sync import SyncOutbox

# Keep the service importable when SQLAlchemy's async extras are unavailable to
# the editor/runtime; the session is only used for its ``add`` and ``flush``
# methods here.
AsyncSession = Any


# These models are copied into a store node as reference data.  Transactional
# data (stock balances, batches, sales, etc.) is deliberately not refreshed
# from the cloud: a node may have valid unsent local activity.
_EDGE_REFERENCE_ENTITY_TYPES = {
    "branch", "cash_point", "cash_point_set", "membership", "product", "product_catalogue",
    "supplier", "tenant", "tenant_membership", "tenant_settings", "user", "ward", "bed",
    "diagnostic_test",
}


async def _queue_store_reference_refresh(db: AsyncSession, tenant_id: uuid.UUID,
                                         action: str, entity_type: str) -> None:
    """Tell each active store node to fetch a fresh safe reference snapshot.

    The notification contains no business data.  Its monotonically ordered
    delivery sequence lets a store retry safely after an interrupted exchange.
    """
    if entity_type not in _EDGE_REFERENCE_ENTITY_TYPES:
        return
    nodes = (await db.scalars(select(StoreNode).where(
        StoreNode.tenant_id == tenant_id, StoreNode.active.is_(True)))).all()
    for node in nodes:
        checkpoint = await db.scalar(select(EdgeReplicationCheckpoint).where(
            EdgeReplicationCheckpoint.node_id == node.id).with_for_update())
        if not checkpoint:
            checkpoint = EdgeReplicationCheckpoint(node_id=node.id)
            db.add(checkpoint)
            await db.flush()
        latest = await db.scalar(select(func.max(EdgeReplicationOutbox.delivery_sequence)).where(
            EdgeReplicationOutbox.node_id == node.id))
        db.add(EdgeReplicationOutbox(
            tenant_id=tenant_id,
            node_id=node.id,
            delivery_sequence=int(latest or 0) + 1,
            message_type="reference.refresh",
            payload={"action": action, "entity_type": entity_type},
        ))


async def audit(db: AsyncSession, tenant_id: uuid.UUID, action: str, entity_type: str,
                entity_id: str, after: dict[str, Any] | None,
                device_id: str | None, before: dict[str, Any] | None = None,
                reason: str | None = None) -> AuditEvent:
    event = AuditEvent(tenant_id=tenant_id, action=action, entity_type=entity_type,
                       entity_id=entity_id, before_data=before, after_data=after,
                       actor_id=current_audit_actor(), device_id=device_id, reason=reason)
    db.add(event)
    await db.flush()
    db.add(SyncOutbox(tenant_id=tenant_id, event_id=event.id, action=action,
                      entity_type=entity_type, entity_id=entity_id, payload=after,
                      ))
    await _queue_store_reference_refresh(db, tenant_id, action, entity_type)
    return event


__all__ = ["audit"]
