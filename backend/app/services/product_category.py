"""Tenant product-category register: the controlled vocabulary for Product.category."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.catalog import Product, ProductCategory


def normalize_name(name: str) -> str:
    """Collapse whitespace; case is preserved but resolved case-insensitively."""
    return " ".join(str(name).split()).strip()


async def list_categories(db: AsyncSession, tenant_id: uuid.UUID,
                          include_inactive: bool = False) -> list[ProductCategory]:
    statement = select(ProductCategory).where(ProductCategory.tenant_id == tenant_id)
    if not include_inactive:
        statement = statement.where(ProductCategory.active.is_(True))
    return list((await db.scalars(statement.order_by(ProductCategory.name))).all())


async def create_category(db: AsyncSession, tenant_id: uuid.UUID, values: dict) -> ProductCategory:
    name = normalize_name(values["name"])
    if not name:
        raise ValueError("category name is required")
    existing = await db.scalar(select(ProductCategory).where(
        ProductCategory.tenant_id == tenant_id,
        func.lower(ProductCategory.name) == name.lower()))
    if existing:
        if not existing.active:
            existing.active = True
        return existing
    record = ProductCategory(tenant_id=tenant_id, name=name,
                             description=(values.get("description") or None))
    db.add(record)
    await db.flush()
    return record


async def get_or_create_category(db: AsyncSession, tenant_id: uuid.UUID, name: str) -> ProductCategory:
    """Bulk imports must not fail on a vocabulary gap; register the value instead."""
    normalized = normalize_name(name)
    if not normalized:
        normalized = "general"
    return await create_category(db, tenant_id, {"name": normalized})


async def category_exists(db: AsyncSession, tenant_id: uuid.UUID, name: str) -> bool:
    normalized = normalize_name(name)
    return bool(await db.scalar(select(ProductCategory.id).where(
        ProductCategory.tenant_id == tenant_id,
        func.lower(ProductCategory.name) == normalized.lower(),
        ProductCategory.active.is_(True))))


__all__ = ["category_exists", "create_category", "get_or_create_category",
           "list_categories", "normalize_name"]
