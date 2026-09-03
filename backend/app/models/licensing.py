import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, JSON, Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDAuditMixin


class AdminSystemLicense(UUIDAuditMixin, Base):
    __tablename__ = "admin_system_licenses"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    company_limit: Mapped[int] = mapped_column(Integer, default=1)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class TenantModuleLicense(UUIDAuditMixin, Base):
    __tablename__ = "tenant_module_licenses"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    module: Mapped[str] = mapped_column(String(40))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("tenant_id", "module"),)


class LicensePlan(UUIDAuditMixin, Base):
    """A system-super-admin managed annual product offering."""
    __tablename__ = "license_plans"
    name: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    description: Mapped[str] = mapped_column(String(500), default="")
    company_limit: Mapped[int] = mapped_column(Integer, default=0)
    cash_point_limit: Mapped[int] = mapped_column(Integer, default=1)
    modules: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Payment providers accept minor-unit amounts.  An annual enterprise plan
    # can exceed a signed 32-bit integer (about NGN 21.5m in kobo), so use a
    # 64-bit database value for both the catalog and its payment records.
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="NGN")
    # Branding is deliberately an opt-in annual add-on, rather than an
    # implicit capability of every tenant subscription.
    branding_available: Mapped[bool] = mapped_column(Boolean, default=False)
    branding_addon_amount: Mapped[int] = mapped_column(BigInteger, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class LicensePayment(UUIDAuditMixin, Base):
    __tablename__ = "license_payments"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    provider: Mapped[str] = mapped_column(String(20))
    reference: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    license_kind: Mapped[str] = mapped_column(String(30))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="NGN")
    status: Mapped[str] = mapped_column(String(30), default="pending")
