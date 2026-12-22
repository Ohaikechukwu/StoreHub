import uuid
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.core.licensing import ALL_MODULES
from app.core.password_policy import validate_strong_password


class PlatformTenantCreate(BaseModel):
    tenant_name: str = Field(min_length=2, max_length=160)
    tenant_slug: str | None = Field(default=None, min_length=2, max_length=80)
    currency: str = Field(default="NGN", min_length=3, max_length=3)
    owner_full_name: str = Field(min_length=2, max_length=160)
    owner_email: EmailStr
    owner_password: str = Field(min_length=12, max_length=128)
    company_limit: int = Field(default=1, ge=1, le=1000)
    license_plan_id: uuid.UUID
    branding_enabled: bool = False
    operating_mode: Literal["online", "offline", "hybrid"] = "online"

    @field_validator("owner_password")
    @classmethod
    def validate_owner_password(cls, value: str) -> str:
        return validate_strong_password(value)


class PlatformTenantStatusUpdate(BaseModel):
    active: bool


class PlatformTenantOperatingModeUpdate(BaseModel):
    operating_mode: Literal["online", "offline", "hybrid"]


class PlatformTenantLicenseUpdate(BaseModel):
    licensed_modules: list[str] | None = Field(default=None, max_length=20)


class PlatformTenantSubscriptionUpdate(BaseModel):
    license_plan_id: uuid.UUID
    branding_enabled: bool = False


class PlatformStockZeroRequest(BaseModel):
    reason: str = Field(min_length=4, max_length=2000)
    branch_id: uuid.UUID | None = None
    product_ids: list[uuid.UUID] | None = Field(default=None, max_length=5000)


class PlatformMemberModuleUpdate(BaseModel):
    licensed_modules: list[str] = Field(default_factory=list, max_length=20)


class AdminSystemLicenseUpdate(BaseModel):
    company_limit: int = Field(ge=1, le=1000)


class LicensePlanCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(default="", max_length=500)
    company_limit: int = Field(default=0, ge=0, le=1000)
    cash_point_limit: int = Field(default=1, ge=1, le=10000)
    # A plan may include every licensed workspace. Keep this tied to the
    # canonical module catalogue so plan validation never lags behind it.
    modules: list[str] = Field(default_factory=list, max_length=len(ALL_MODULES))
    # Keep below JavaScript's exact-integer limit because the web client sends
    # this value as JSON.  This still supports annual prices up to NGN 90tn
    # when NGN is expressed in kobo.
    amount: int = Field(gt=0, le=9_000_000_000_000_000)
    currency: str = Field(default="NGN", min_length=3, max_length=3)
    branding_available: bool = False
    branding_addon_amount: int = Field(default=0, ge=0, le=9_000_000_000_000_000)
    active: bool = True
    sort_order: int = Field(default=0, ge=0, le=10000)


class LicensePlanUpdate(LicensePlanCreate):
    pass
