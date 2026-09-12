import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, JSON, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDAuditMixin


class SyncCommand(UUIDAuditMixin, Base):
    __tablename__ = "sync_commands"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    command_id: Mapped[str] = mapped_column(String(100))
    device_id: Mapped[str] = mapped_column(String(100))
    command_type: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    attempts: Mapped[int] = mapped_column(default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    dead_lettered: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("tenant_id", "command_id"),)


class SyncDevice(UUIDAuditMixin, Base):
    __tablename__ = "sync_devices"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    device_id: Mapped[str] = mapped_column(String(120))
    name: Mapped[str] = mapped_column(String(160))
    platform: Mapped[str] = mapped_column(String(40), default="web")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (UniqueConstraint("tenant_id", "device_id"),)


class SyncOutboxPosition(Base):
    __tablename__ = "sync_outbox_positions"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    last_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SyncOutbox(UUIDAuditMixin, Base):
    __tablename__ = "sync_outbox"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    delivery_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("audit_events.id"), unique=True, index=True)
    action: Mapped[str] = mapped_column(String(80))
    entity_type: Mapped[str] = mapped_column(String(80))
    entity_id: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    __table_args__ = (UniqueConstraint("tenant_id", "delivery_sequence", name="uq_sync_outbox_delivery"),)


@event.listens_for(SyncOutbox, "before_insert")
def assign_outbox_sequence(mapper, connection, target):
    """Serialize publication per tenant until COMMIT, including first publication.

    A database sequence alone would still let a later position commit first.
    This counter row is updated in the publishing transaction, so another
    publisher cannot obtain its position until this transaction ends.
    """
    if connection.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif connection.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise RuntimeError("sync publication requires PostgreSQL or SQLite")
    positions = SyncOutboxPosition.__table__
    statement = insert(positions).values(tenant_id=target.tenant_id, last_sequence=1)
    statement = statement.on_conflict_do_update(
        index_elements=[positions.c.tenant_id],
        set_={"last_sequence": positions.c.last_sequence + 1},
    ).returning(positions.c.last_sequence)
    target.delivery_sequence = connection.scalar(statement)


class SyncConflict(UUIDAuditMixin, Base):
    __tablename__ = "sync_conflicts"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    command_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sync_commands.id"), index=True)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    resolution_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
