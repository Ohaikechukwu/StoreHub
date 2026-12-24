import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDAuditMixin


class Customer(UUIDAuditMixin, Base):
    __tablename__ = "customers"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    customer_number: Mapped[str] = mapped_column(String(60), index=True)
    name: Mapped[str] = mapped_column(String(180))
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Maximum outstanding credit this customer may hold at once. Null means
    # the company has set no limit for this customer.
    credit_limit: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class CustomerNote(UUIDAuditMixin, Base):
    __tablename__ = "customer_notes"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    body: Mapped[str] = mapped_column(Text)
    note_type: Mapped[str] = mapped_column(String(40), default="general")


class CustomerFollowUp(UUIDAuditMixin, Base):
    __tablename__ = "customer_follow_ups"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    assigned_to_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(240))
    due_date: Mapped[Date | None] = mapped_column(Date, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(30), default="open", index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LoyaltyProgram(UUIDAuditMixin, Base):
    __tablename__ = "loyalty_programs"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), unique=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    points_per_currency: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0)
    redemption_value_per_point: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0)
    minimum_redemption_points: Mapped[int] = mapped_column(Integer, default=0)
    expiry_days: Mapped[int | None] = mapped_column(Integer, nullable=True)


class CustomerLoyaltyAccount(UUIDAuditMixin, Base):
    __tablename__ = "customer_loyalty_accounts"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    points_balance: Mapped[Decimal] = mapped_column(Numeric(14, 3), default=0)
    __table_args__ = (UniqueConstraint("tenant_id", "customer_id"),)


class LoyaltyTransaction(UUIDAuditMixin, Base):
    __tablename__ = "loyalty_transactions"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_loyalty_accounts.id"), index=True)
    sale_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sales.id"), nullable=True, index=True)
    sale_return_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sale_returns.id"), nullable=True, index=True)
    transaction_type: Mapped[str] = mapped_column(String(30), index=True)
    points: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    note: Mapped[str | None] = mapped_column(String(240), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    # Sale earn/redeem operations are made idempotent in the service layer.
    # Return transactions must remain distinct for each partial return.


class TaxRate(UUIDAuditMixin, Base):
    __tablename__ = "tax_rates"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    rate: Mapped[Decimal] = mapped_column(Numeric(8, 4))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)


class Expense(UUIDAuditMixin, Base):
    __tablename__ = "expenses"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    branch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    category: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(240))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    payment_method: Mapped[str] = mapped_column(String(30), default="cash")
    status: Mapped[str] = mapped_column(String(20), default="posted")


class Promotion(UUIDAuditMixin, Base):
    """A tenant-configured price promotion applied automatically at checkout.

    The engine is best-discount-wins per sale line: overlapping promotions
    never stack, so a posted receipt's discount is always explainable as the
    single best eligible promotion for that line.
    """

    __tablename__ = "promotions"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    # Null targets every branch; a value scopes the promotion to one branch.
    branch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("branches.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    # percent_off: value is 0-100 off the line total; amount_off: value is a
    # flat per-unit discount capped at the unit price.
    kind: Mapped[str] = mapped_column(String(20))
    value: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    # product: scope_values holds product IDs; category: holds category names.
    scope_type: Mapped[str] = mapped_column(String(20))
    scope_values: Mapped[list] = mapped_column(JSON, default=list)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (
        Index("ix_promotions_tenant_active", "tenant_id", "active"),
        Index("ix_promotions_tenant_window", "tenant_id", "starts_at", "ends_at"),
    )


class AlertDelivery(UUIDAuditMixin, Base):
    """Dedupe ledger for operational alerts so daily digests stay daily.

    ``dedupe_key`` is an arbitrary stable key per alert (a branch, a debtor,
    or a date) — a repeated trigger within the cooldown updates the row
    instead of sending again.
    """

    __tablename__ = "alert_deliveries"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    alert_type: Mapped[str] = mapped_column(String(40), index=True)
    dedupe_key: Mapped[str] = mapped_column(String(200))
    last_sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("tenant_id", "alert_type", "dedupe_key", name="uq_alert_deliveries_key"),)
