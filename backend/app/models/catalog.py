import uuid
from decimal import Decimal

from sqlalchemy import Boolean, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDAuditMixin


class Product(UUIDAuditMixin, Base):
    __tablename__ = "products"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    sku: Mapped[str] = mapped_column(String(80))
    barcode: Mapped[str | None] = mapped_column(String(120), nullable=True)
    name: Mapped[str] = mapped_column(String(200))
    manufacturer: Mapped[str | None] = mapped_column(String(160), nullable=True)
    generic_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    strength: Mapped[str | None] = mapped_column(String(80), nullable=True)
    dosage_form: Mapped[str | None] = mapped_column(String(80), nullable=True)
    pack_description: Mapped[str | None] = mapped_column(String(120), nullable=True)
    category: Mapped[str] = mapped_column(String(80), default="general")
    # Operational ownership prevents store, pharmacy, hospital, and laboratory
    # teams from browsing each other's stock in shared tenants.
    service_area: Mapped[str] = mapped_column(String(24), default="store", index=True)
    unit: Mapped[str] = mapped_column(String(20), default="unit")
    purchase_unit: Mapped[str | None] = mapped_column(String(20), nullable=True)
    purchase_unit_quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    selling_price: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    cost_price: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    pricing_method: Mapped[str] = mapped_column(String(20), default="manual")
    markup_value: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    reorder_level: Mapped[int] = mapped_column(Integer, default=0)
    reorder_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    controlled: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Catalogue imports are procurement references. A product becomes eligible
    # for POS only after a supplier PO receipt records stock and its price.
    pos_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("tenant_id", "sku"),
                      UniqueConstraint("tenant_id", "barcode"),
                      Index("ix_products_tenant_name", "tenant_id", "name"),
                      Index("ix_products_tenant_manufacturer", "tenant_id", "manufacturer"),
                      Index("ix_products_tenant_pos_enabled", "tenant_id", "pos_enabled"))


class ProductPriceHistory(UUIDAuditMixin, Base):
    """Immutable record of a product's price/cost change and its reason."""

    __tablename__ = "product_price_history"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    selling_price: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    cost_price: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    reason: Mapped[str | None] = mapped_column(String(240), nullable=True)
    source_type: Mapped[str] = mapped_column(String(40), default="catalogue")
    changed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class ProductCategory(UUIDAuditMixin, Base):
    """Tenant-owned product category register.

    Product.category stores the (case-preserved) category name; this table is
    the controlled vocabulary tenants manage themselves. Keeping the name as
    the join value preserves existing data and cross-node CSV compatibility.
    """

    __tablename__ = "product_categories"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str | None] = mapped_column(String(240), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("tenant_id", "name"),
                      Index("ix_product_categories_tenant_active", "tenant_id", "active"))
