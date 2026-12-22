from decimal import Decimal
from typing import Any
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator


class TenantCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    slug: str | None = Field(default=None, min_length=2, max_length=80)
    custom_domain: str | None = Field(default=None, max_length=255)
    currency: str = Field(default="NGN", min_length=3, max_length=3)


class TenantSettingsUpdate(BaseModel):
    brand_name: str | None = Field(default=None, max_length=160)
    logo_url: str | None = Field(default=None, max_length=500)
    favicon_url: str | None = Field(default=None, max_length=500)
    login_background_url: str | None = Field(default=None, max_length=500)
    login_eyebrow: str | None = Field(default=None, max_length=120)
    login_headline: str | None = Field(default=None, max_length=240)
    login_description: str | None = Field(default=None, max_length=500)
    login_footer: str | None = Field(default=None, max_length=160)
    login_badges: list[str] = Field(default_factory=list, max_length=3)
    primary_color: str = Field(default="#2563eb", max_length=20)
    secondary_color: str = Field(default="#0f172a", max_length=20)
    timezone: str = Field(default="Africa/Lagos", min_length=1, max_length=64)
    enabled_modules: list[str] = Field(default_factory=list, max_length=30)
    # Tenant settings also contain scoped structured policies (for example
    # HMO configuration).  Individual policy endpoints remain responsible for
    # validating their own object shape.
    feature_flags: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as error:
            raise ValueError("use an IANA timezone such as Africa/Lagos") from error
        return value


class BranchCreate(BaseModel):
    tenant_id: uuid.UUID
    name: str = Field(min_length=2, max_length=160)
    # Codes are assigned by the API and are immutable after creation.
    code: str | None = Field(default=None, max_length=40)


class ProductCreate(BaseModel):
    tenant_id: uuid.UUID
    stock_code: str | None = Field(default=None, max_length=80,
                                   description="Optional internal stock code. A reference code is generated when omitted.")
    barcode: str | None = Field(default=None, max_length=120)
    name: str = Field(min_length=2, max_length=200)
    manufacturer: str | None = Field(default=None, max_length=160)
    generic_name: str | None = Field(default=None, max_length=200)
    strength: str | None = Field(default=None, max_length=80)
    dosage_form: str | None = Field(default=None, max_length=80)
    pack_description: str | None = Field(default=None, max_length=120)
    selling_price: Decimal = Field(default=Decimal("0"), ge=0)
    cost_price: Decimal = Field(default=Decimal("0"), ge=0)
    category: str = "general"
    service_area: str = "store"
    unit: str = "unit"
    purchase_unit: str | None = Field(default=None, max_length=20)
    purchase_unit_quantity: Decimal | None = Field(default=None, gt=0)
    reorder_level: int = Field(default=0, ge=0)
    reorder_max: int | None = Field(default=None, ge=0)
    controlled: bool = False
    active: bool = True

    @field_validator("service_area")
    @classmethod
    def valid_service_area(cls, value: str) -> str:
        value = value.lower().strip()
        if value not in {"store", "pharmacy", "hospital", "laboratory"}:
            raise ValueError("service_area must be store, pharmacy, hospital, or laboratory")
        return value


class ProductImportRow(BaseModel):
    stock_code: str | None = Field(default=None, max_length=80,
                                   description="Optional internal stock code")
    barcode: str | None = Field(default=None, max_length=120)
    name: str = Field(min_length=2, max_length=200)
    manufacturer: str | None = Field(default=None, max_length=160)
    generic_name: str | None = Field(default=None, max_length=200)
    strength: str | None = Field(default=None, max_length=80)
    dosage_form: str | None = Field(default=None, max_length=80)
    pack_description: str | None = Field(default=None, max_length=120)
    selling_price: Decimal = Field(default=Decimal("0"), ge=0)
    cost_price: Decimal = Field(default=Decimal("0"), ge=0)
    category: str = "store"
    service_area: str = "store"
    unit: str = "unit"
    purchase_unit: str | None = Field(default=None, max_length=20)
    purchase_unit_quantity: Decimal | None = Field(default=None, gt=0)
    reorder_level: int = Field(default=0, ge=0)
    reorder_max: int | None = Field(default=None, ge=0)
    controlled: bool = False


class ProductImport(BaseModel):
    tenant_id: uuid.UUID
    # The web client sends long imports in small, recoverable chunks. There is
    # intentionally no catalogue-wide ceiling: every chunk is idempotent.
    items: list[ProductImportRow] = Field(min_length=1)


class ProductUpdate(BaseModel):
    tenant_id: uuid.UUID
    stock_code: str | None = Field(default=None, max_length=80)
    barcode: str | None = Field(default=None, max_length=120)
    name: str | None = Field(default=None, min_length=2, max_length=200)
    manufacturer: str | None = Field(default=None, max_length=160)
    generic_name: str | None = Field(default=None, max_length=200)
    strength: str | None = Field(default=None, max_length=80)
    dosage_form: str | None = Field(default=None, max_length=80)
    pack_description: str | None = Field(default=None, max_length=120)
    selling_price: Decimal | None = Field(default=None, ge=0)
    cost_price: Decimal | None = Field(default=None, ge=0)
    category: str | None = Field(default=None, max_length=80)
    service_area: str | None = Field(default=None, max_length=24)
    unit: str | None = Field(default=None, max_length=20)
    purchase_unit: str | None = Field(default=None, max_length=20)
    purchase_unit_quantity: Decimal | None = Field(default=None, gt=0)
    reorder_level: int | None = Field(default=None, ge=0)
    reorder_max: int | None = Field(default=None, ge=0)
    controlled: bool | None = None
    active: bool | None = None
    # Manual override for POS sellability: normally granted by a PO receipt
    # or granted at stock-upload time, but staff may toggle it here.
    pos_enabled: bool | None = None
    price_change_reason: str | None = Field(default=None, max_length=240)

    @field_validator("service_area")
    @classmethod
    def valid_service_area(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.lower().strip()
        if value not in {"store", "pharmacy", "hospital", "laboratory"}:
            raise ValueError("service_area must be store, pharmacy, hospital, or laboratory")
        return value


class ProductServiceAreaBulkUpdate(BaseModel):
    product_ids: list[uuid.UUID] = Field(min_length=1, max_length=1000)
    service_area: str

    @field_validator("service_area")
    @classmethod
    def valid_service_area(cls, value: str) -> str:
        value = value.lower().strip()
        if value not in {"store", "pharmacy", "hospital", "laboratory"}:
            raise ValueError("service_area must be store, pharmacy, hospital, or laboratory")
        return value


class ProductCategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=240)


class ProductCategoryUpdate(BaseModel):
    description: str | None = Field(default=None, max_length=240)
    active: bool | None = None
