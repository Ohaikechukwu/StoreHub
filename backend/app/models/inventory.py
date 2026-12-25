import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDAuditMixin


class ProductBatch(UUIDAuditMixin, Base):
    __tablename__ = "product_batches"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    batch_number: Mapped[str] = mapped_column(String(80))
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), default=0)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    __table_args__ = (UniqueConstraint("tenant_id", "branch_id", "product_id", "batch_number"),)


class StockTransfer(UUIDAuditMixin, Base):
    __tablename__ = "stock_transfers"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    source_branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"))
    destination_branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"))
    status: Mapped[str] = mapped_column(String(20), default="posted")
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)


class StockTransferLine(UUIDAuditMixin, Base):
    __tablename__ = "stock_transfer_lines"
    transfer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_transfers.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"))
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    batch_number: Mapped[str | None] = mapped_column(String(80), nullable=True)


class StockCount(UUIDAuditMixin, Base):
    __tablename__ = "stock_counts"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="posted")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class StockCountLine(UUIDAuditMixin, Base):
    __tablename__ = "stock_count_lines"
    stock_count_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_counts.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"))
    expected_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    counted_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    variance: Mapped[Decimal] = mapped_column(Numeric(14, 3))


class StockReset(UUIDAuditMixin, Base):
    """A platform-initiated reset that zeroes stock balances.

    The document header for a super-admin stock zeroing: movements carry
    reference_type="stock_reset" / reference_id pointing here, the audit
    event carries the full before-state, so nothing is silently lost.
    """

    __tablename__ = "stock_resets"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    branch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("branches.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="posted")
    reason: Mapped[str] = mapped_column(Text)
    requested_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    products_affected: Mapped[int] = mapped_column(default=0)
    total_value: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)


class InventoryWriteOff(UUIDAuditMixin, Base):
    """A permanently posted expired, damaged, or lost stock write-off."""
    __tablename__ = "inventory_write_offs"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    batch_number: Mapped[str] = mapped_column(String(80))
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    reason: Mapped[str] = mapped_column(String(240))
    condition: Mapped[str] = mapped_column(String(30), default="expired")
    written_off_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)


class StockMovement(UUIDAuditMixin, Base):
    __tablename__ = "stock_movements"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    # Preserve the cost used for this movement.  A product's current cost is
    # mutable, so reports must never reconstruct historic batch movements from
    # the latest catalogue price.
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    movement_type: Mapped[str] = mapped_column(String(30))
    batch_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reference_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reference_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class StockBalance(UUIDAuditMixin, Base):
    __tablename__ = "stock_balances"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), default=0)
    __table_args__ = (UniqueConstraint("tenant_id", "branch_id", "product_id"),)


class StockTake(UUIDAuditMixin, Base):
    """A guided stock-taking event (annual, quarterly, or ad-hoc).

    Creating a take snapshots the expected shelf quantity per product so
    counters work from a frozen list even over a multi-hour (or multi-day)
    count; partial saves are server-side so a power cut never loses entered
    figures. Blind mode hides expected quantities from counters until the
    review stage. Finalizing hands the counted lines to the ordinary count
    posting engine, which depletes shortages FEFO and journals the variance.
    """

    __tablename__ = "stock_takes"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    mode: Mapped[str] = mapped_column(String(10), default="open")  # blind | open
    status: Mapped[str] = mapped_column(String(20), default="counting", index=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    posted_count_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("stock_counts.id"), nullable=True, index=True)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)


class StockTakeLine(UUIDAuditMixin, Base):
    __tablename__ = "stock_take_lines"
    stock_take_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_takes.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    expected_snapshot: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    counted_quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    counted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    counted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    skipped: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(String(240), nullable=True)
