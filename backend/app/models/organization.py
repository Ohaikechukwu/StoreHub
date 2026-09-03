import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDAuditMixin


class Tenant(UUIDAuditMixin, Base):
    __tablename__ = "tenants"
    name: Mapped[str] = mapped_column(String(160))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    # This opaque identifier is safe to place in a browser URL.  ``id`` remains
    # the internal primary key and is never used to select a tenant at sign-in.
    public_id: Mapped[uuid.UUID] = mapped_column(default=uuid.uuid4, unique=True)
    custom_domain: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default="NGN")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # This is a company deployment policy, not a browser preference. Offline
    # and hybrid tenants require an enrolled store-local node before use.
    operating_mode: Mapped[str] = mapped_column(String(20), default="online")
    # Optional product modules are assigned by the platform, not by tenant admins.
    licensed_modules: Mapped[list[str]] = mapped_column(JSON, default=list)
    # The active pricing plan is the source of the tenant's POS capacity.
    license_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("license_plans.id"), nullable=True, index=True
    )
    license_plan_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Tenants without a paid/assigned plan cannot provision a POS terminal.
    cash_point_limit: Mapped[int] = mapped_column(Integer, default=0)
    # Custom tenant identity (logos, colours, and login copy) is a paid
    # add-on. The expiry is stored independently so a renewal can explicitly
    # include or exclude branding.
    branding_licensed: Mapped[bool] = mapped_column(Boolean, default=False)
    branding_license_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class TenantSettings(UUIDAuditMixin, Base):
    __tablename__ = "tenant_settings"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), unique=True, index=True)
    brand_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    logo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    favicon_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    login_background_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Tenant-owned copy for the public workspace sign-in page.  These remain
    # optional so existing tenants retain the platform defaults until branded.
    login_eyebrow: Mapped[str | None] = mapped_column(String(120), nullable=True)
    login_headline: Mapped[str | None] = mapped_column(String(240), nullable=True)
    login_description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    login_footer: Mapped[str | None] = mapped_column(String(160), nullable=True)
    login_badges: Mapped[list[str]] = mapped_column(JSON, default=list)
    primary_color: Mapped[str] = mapped_column(String(20), default="#2563eb")
    secondary_color: Mapped[str] = mapped_column(String(20), default="#0f172a")
    # Reporting periods follow the company's trading day rather than the API
    # server's clock. Africa/Lagos is the default for the initial market.
    timezone: Mapped[str] = mapped_column(String(64), default="Africa/Lagos")
    enabled_modules: Mapped[list[str]] = mapped_column(JSON, default=list)
    feature_flags: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Branch(UUIDAuditMixin, Base):
    __tablename__ = "branches"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    code: Mapped[str] = mapped_column(String(40))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("tenant_id", "code"),)


class Employee(UUIDAuditMixin, Base):
    __tablename__ = "employees"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    # An employee is an employment record. A linked user account is optional so
    # companies can record staff who should not be able to sign in.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    supervisor_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("employees.id"), nullable=True, index=True
    )
    employee_number: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(160))
    email: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    job_title: Mapped[str | None] = mapped_column(String(120), nullable=True)
    department: Mapped[str | None] = mapped_column(String(120), nullable=True)
    hire_date: Mapped[date | None] = mapped_column(nullable=True)
    employment_status: Mapped[str] = mapped_column(String(20), default="active")
    # ``role`` remains the employee's operational/job role for compatibility.
    # Login permissions are defined only by TenantMembership.role.
    role: Mapped[str] = mapped_column(String(40), default="cashier")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (
        UniqueConstraint("tenant_id", "email"),
        UniqueConstraint("tenant_id", "employee_number", name="uq_employees_tenant_number"),
        UniqueConstraint("tenant_id", "user_id", name="uq_employees_tenant_user"),
    )
