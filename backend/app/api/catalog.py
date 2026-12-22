import re
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize, create_default_roles, require_permission
from app.core.config import settings
from app.core.licensing import (LICENSED_MODULES, get_licensed_modules,
                                normalize_enabled_modules)
from app.core.security import CurrentActor, assert_branch_access, current_actor
from app.db.session import get_db
from app.models.catalog import Product, ProductCategory, ProductPriceHistory
from app.models.organization import Branch, Employee, Tenant, TenantSettings
from app.models.licensing import LicensePlan
from app.schemas.catalog import (
    BranchCreate,
    ProductCategoryCreate,
    ProductCategoryUpdate,
    ProductCreate,
    ProductImport,
    ProductServiceAreaBulkUpdate,
    ProductUpdate,
    TenantCreate,
    TenantSettingsUpdate,
)
from app.services.audit import audit
from app.services.catalog import product_search_filter, supplied_or_generated_sku
from app.services import product_category as category_register

router = APIRouter(prefix="/catalog", tags=["catalog"])

BRANDING_SETTING_FIELDS = {
    "brand_name", "logo_url", "favicon_url", "login_background_url",
    "login_eyebrow", "login_headline", "login_description", "login_footer",
    "login_badges", "primary_color", "secondary_color",
}


def branding_is_active(tenant: Tenant) -> bool:
    expiry = tenant.branding_license_expires_at
    return bool(tenant.branding_licensed and (expiry is None or expiry >= datetime.now(timezone.utc)))


async def next_branch_code(db: AsyncSession, tenant_id: uuid.UUID) -> str:
    """Generate a stable, human-readable branch code without client input."""
    existing = set((await db.scalars(select(Branch.code).where(Branch.tenant_id == tenant_id))).all())
    sequence = 1
    while f"BR-{sequence:04d}" in existing:
        sequence += 1
    return f"BR-{sequence:04d}"


def product_response(item: Product) -> dict:
    return {"id": str(item.id), "stock_code": item.sku, "name": item.name,
            "manufacturer": item.manufacturer,
            "generic_name": item.generic_name, "strength": item.strength,
            "dosage_form": item.dosage_form, "pack_description": item.pack_description,
            "barcode": item.barcode, "category": item.category, "service_area": item.service_area, "unit": item.unit,
            "purchase_unit": item.purchase_unit,
            "purchase_unit_quantity": str(item.purchase_unit_quantity) if item.purchase_unit_quantity is not None else None,
            "selling_price": str(item.selling_price), "cost_price": str(item.cost_price),
            "pricing_method": item.pricing_method,
            "markup_value": str(item.markup_value) if item.markup_value is not None else None,
            "reorder_level": item.reorder_level, "reorder_max": item.reorder_max,
            "controlled": item.controlled,
            "active": item.active, "pos_enabled": item.pos_enabled}


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "tenant"


@router.post("/tenants")
async def create_tenant(data: TenantCreate, db: AsyncSession = Depends(get_db)):
    # Controlled signup, licensed company creation, and platform provisioning
    # are the only production paths. Keeping this bootstrap helper reachable
    # on an internet-facing deployment creates orphan tenants without an owner
    # or entitlement record.
    if settings.environment.lower() != "development":
        raise HTTPException(404, "not found")
    tenant = Tenant(name=data.name, slug=data.slug or slugify(data.name),
                    custom_domain=data.custom_domain, currency=data.currency.upper())
    db.add(tenant)
    await db.flush()
    await audit(db, tenant.id, "tenant.created", "tenant", str(tenant.id),
                {"name": tenant.name, "currency": tenant.currency}, None)
    db.add(TenantSettings(tenant_id=tenant.id, brand_name=tenant.name,
                          enabled_modules=["store", "inventory", "stock", "accounting"]))
    await db.commit()
    await create_default_roles(db, tenant.id)
    await db.refresh(tenant)
    return {"id": str(tenant.id), "name": tenant.name, "slug": tenant.slug, "currency": tenant.currency}


@router.get("/tenant/resolve")
async def resolve_tenant(public_id: uuid.UUID | None = Query(default=None),
                         slug: str | None = Query(default=None), host: str | None = Query(default=None),
                         db: AsyncSession = Depends(get_db)):
    if not public_id and not slug and not host:
        raise HTTPException(400, "provide public_id, slug, or host")
    if public_id:
        tenant = await db.scalar(select(Tenant).where(Tenant.public_id == public_id))
    elif slug:
        tenant = await db.scalar(select(Tenant).where(Tenant.slug == slug))
    else:
        tenant = await db.scalar(select(Tenant).where(Tenant.custom_domain == host))
    if not tenant:
        raise HTTPException(404, "tenant not found")
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == tenant.id))
    plan = await db.get(LicensePlan, tenant.license_plan_id) if tenant.license_plan_id else None
    licensed_branding = branding_is_active(tenant)
    return {"tenant_id": str(tenant.id), "public_id": str(tenant.public_id), "slug": tenant.slug, "name": tenant.name,
            "currency": tenant.currency, "cash_point_limit": tenant.cash_point_limit,
            "branding_licensed": licensed_branding,
            "branding_license_expires_at": tenant.branding_license_expires_at.isoformat()
            if tenant.branding_license_expires_at else None,
            "subscription_plan": {
                "id": str(plan.id), "name": plan.name,
                "expires_at": tenant.license_plan_expires_at.isoformat()
                if tenant.license_plan_expires_at else None,
            } if plan else None, "settings": {
                # The public login route must never continue serving a custom
                # identity after the paid branding entitlement ends.
                "brand_name": settings.brand_name if licensed_branding and settings else "Superstore Health Suite",
                "logo_url": settings.logo_url if licensed_branding and settings else None,
                "favicon_url": settings.favicon_url if licensed_branding and settings else None,
                "login_background_url": settings.login_background_url if licensed_branding and settings else None,
                "login_eyebrow": settings.login_eyebrow if licensed_branding and settings else None,
                "login_headline": settings.login_headline if licensed_branding and settings else None,
                "login_description": settings.login_description if licensed_branding and settings else None,
                "login_footer": settings.login_footer if licensed_branding and settings else None,
                "login_badges": settings.login_badges or [] if licensed_branding and settings else [],
                "primary_color": settings.primary_color if licensed_branding and settings else "#2563eb",
                "secondary_color": settings.secondary_color if licensed_branding and settings else "#0f172a",
                "timezone": settings.timezone if settings else "Africa/Lagos",
                "enabled_modules": settings.enabled_modules if settings else [],
                "licensed_modules": await get_licensed_modules(db, tenant.id),
                # Tenant resolution is a public login-page endpoint. Never
                # expose operational configuration (which can include payment
                # credentials) through it.
                "feature_flags": {},
            }}


@router.get("/tenant/settings")
async def get_current_tenant_settings(
    db: AsyncSession = Depends(get_db),
    actor: CurrentActor = Depends(require_permission("catalog.settings.update")),
):
    """Return full settings only to an administrator of the active tenant."""
    tenant = await db.get(Tenant, actor.tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    result = await resolve_tenant(public_id=tenant.public_id, db=db)
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == tenant.id))
    if settings:
        # Settings is an authenticated editing endpoint. Preserve stored values
        # here so a tenant can keep its configuration ready for reactivation;
        # the public resolver above remains the sole source for login branding.
        for field in BRANDING_SETTING_FIELDS:
            result["settings"][field] = getattr(settings, field)
        result["settings"]["feature_flags"] = settings.feature_flags
    else:
        result["settings"]["feature_flags"] = {}
    return result


@router.put("/tenants/{tenant_id}/settings")
async def update_tenant_settings(tenant_id: uuid.UUID, data: TenantSettingsUpdate,
                                  db: AsyncSession = Depends(get_db),
                                  actor: CurrentActor = Depends(require_permission("catalog.settings.update"))):
    if actor.tenant_id != tenant_id:
        raise HTTPException(403, "tenant access denied")
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    enabled_modules = normalize_enabled_modules(data.enabled_modules)
    active_licenses = set(await get_licensed_modules(db, tenant.id))
    unpaid_modules = (set(enabled_modules) & LICENSED_MODULES) - active_licenses
    if unpaid_modules:
        raise HTTPException(403, "company license does not include: " + ", ".join(sorted(unpaid_modules)))
    if "stock" in enabled_modules and "inventory" not in enabled_modules:
        raise HTTPException(422, "Stock requires the Inventory module to be enabled")
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == tenant.id))
    if not settings:
        settings = TenantSettings(tenant_id=tenant.id)
        db.add(settings)
    values = data.model_dump()
    values["enabled_modules"] = enabled_modules
    if not branding_is_active(tenant):
        existing = settings or TenantSettings(tenant_id=tenant.id)
        attempted_customization = [
            field for field in BRANDING_SETTING_FIELDS
            if values[field] != getattr(existing, field)
        ]
        if attempted_customization:
            raise HTTPException(403, "tenant branding requires an active branding add-on")
    for key, value in values.items():
        setattr(settings, key, value)
    await audit(db, tenant.id, "tenant.settings_updated", "tenant_settings", str(settings.id),
                values, None)
    await db.commit()
    return {"tenant_id": str(tenant.id), "settings": values}


@router.post("/branches")
async def create_branch(data: BranchCreate, db: AsyncSession = Depends(get_db),
                        actor: CurrentActor = Depends(require_permission("catalog.branch.create"))):
    if actor.tenant_id != data.tenant_id:
        raise HTTPException(403, "tenant access denied")
    tenant = await db.get(Tenant, data.tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    code = await next_branch_code(db, data.tenant_id)
    branch = Branch(tenant_id=data.tenant_id, name=data.name, code=code)
    db.add(branch)
    await db.flush()
    await audit(db, data.tenant_id, "branch.created", "branch", str(branch.id),
                {"name": branch.name, "code": branch.code}, None)
    await db.commit()
    await db.refresh(branch)
    return {"id": str(branch.id), "tenant_id": str(branch.tenant_id), "code": branch.code}


@router.get("/branches")
async def list_branches(actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "catalog.branch.read")
    statement = select(Branch).where(Branch.tenant_id == actor.tenant_id)
    if actor.branch_ids:
        statement = statement.where(Branch.id.in_(actor.branch_ids))
    branches = (await db.scalars(statement.order_by(Branch.name))).all()
    return [{"id": str(item.id), "name": item.name, "code": item.code,
             "active": item.active} for item in branches]


@router.put("/branches/{branch_id}")
async def update_branch(branch_id: uuid.UUID, data: BranchCreate,
                        actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "catalog.branch.update")
    if data.tenant_id != actor.tenant_id:
        raise HTTPException(403, "tenant access denied")
    branch = await db.scalar(select(Branch).where(
        Branch.id == branch_id, Branch.tenant_id == actor.tenant_id))
    if not branch:
        raise HTTPException(404, "branch not found")
    assert_branch_access(actor, branch.id)
    branch.name = data.name
    await audit(db, actor.tenant_id, "branch.updated", "branch", str(branch.id),
                {"name": branch.name, "code": branch.code}, str(actor.user_id))
    await db.commit()
    return {"id": str(branch.id), "name": branch.name, "code": branch.code}


@router.post("/products")
async def create_product(data: ProductCreate, db: AsyncSession = Depends(get_db),
                         actor: CurrentActor = Depends(require_permission("catalog.product.create"))):
    if actor.tenant_id != data.tenant_id:
        raise HTTPException(403, "tenant access denied")
    if not await db.get(Tenant, data.tenant_id):
        raise HTTPException(404, "tenant not found")
    if data.reorder_max is not None and data.reorder_max < data.reorder_level:
        raise HTTPException(422, "reorder maximum cannot be less than reorder level")
    if data.barcode and await db.scalar(select(Product.id).where(
        Product.tenant_id == data.tenant_id, Product.barcode == data.barcode)):
        raise HTTPException(409, "barcode already belongs to another product")
    values = data.model_dump()
    values["sku"] = supplied_or_generated_sku(values.pop("stock_code"), values["name"])
    # The category is resolved against (or added to) the tenant's register so
    # the dropdown vocabulary grows in one controlled place.
    values["category"] = (await category_register.get_or_create_category(
        db, data.tenant_id, values["category"])).name
    product = Product(**values)
    db.add(product)
    await db.flush()
    db.add(ProductPriceHistory(
        tenant_id=data.tenant_id, product_id=product.id,
        selling_price=product.selling_price, cost_price=product.cost_price,
        reason="Initial product master price", source_type="catalogue_create",
        changed_by_user_id=actor.user_id,
    ))
    await audit(db, data.tenant_id, "product.created", "product", str(product.id),
                {"stock_code": product.sku, "name": product.name}, None)
    await db.commit()
    await db.refresh(product)
    return {"id": str(product.id), "stock_code": product.sku, "name": product.name}


@router.get("/products")
async def list_products(query: str | None = None, category: str | None = None,
                        include_inactive: bool = True, limit: int = 50, offset: int = 0,
                        actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    """Return one small, server-filtered product catalogue page.

    This endpoint deliberately never transfers the full tenant catalogue to a
    browser. It is shared by product management and PO type-ahead lookup.
    """
    await authorize(db, actor, "catalog.product.read")
    filters = [Product.tenant_id == actor.tenant_id]
    employee = await db.scalar(select(Employee).where(Employee.tenant_id == actor.tenant_id,
                                                       Employee.user_id == actor.user_id,
                                                       Employee.active.is_(True)))
    department = (employee.department or "").lower() if employee else ""
    area = next((item for item in ("pharmacy", "hospital", "laboratory", "lab", "store")
                 if item in department), None)
    if area:
        filters.append(Product.service_area == ("laboratory" if area == "lab" else area))
    if not include_inactive:
        filters.append(Product.active.is_(True))
    if category and category != "all":
        filters.append(func.lower(Product.category) == category.lower())
    search = product_search_filter(query, db.get_bind().dialect.name)
    if search is not None:
        filters.append(search)
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    total = await db.scalar(select(func.count()).select_from(Product).where(*filters))
    products = (await db.scalars(select(Product).where(*filters).order_by(
        Product.name, Product.sku).offset(offset).limit(limit))).all()
    return {"items": [product_response(item) for item in products], "total": int(total or 0),
            "limit": limit, "offset": offset, "has_more": offset + len(products) < int(total or 0)}


@router.get("/products/service-area-summary")
async def service_area_summary(actor: CurrentActor = Depends(current_actor),
                               db: AsyncSession = Depends(get_db)):
    """Show classification counts so administrators can complete migration safely."""
    await authorize(db, actor, "catalog.product.read")
    rows = (await db.execute(select(Product.service_area, func.count(Product.id)).where(
        Product.tenant_id == actor.tenant_id).group_by(Product.service_area))).all()
    counts = {str(area or "unclassified"): int(count) for area, count in rows}
    return {"counts": counts, "total": sum(counts.values()),
            "needs_review": counts.get("store", 0)}


@router.post("/products/service-area")
async def classify_products(data: ProductServiceAreaBulkUpdate,
                            actor: CurrentActor = Depends(current_actor),
                            db: AsyncSession = Depends(get_db)):
    """Explicitly classify existing products; every change is audited."""
    await authorize(db, actor, "catalog.product.update")
    products = (await db.scalars(select(Product).where(
        Product.tenant_id == actor.tenant_id, Product.id.in_(data.product_ids)))).all()
    if len(products) != len(set(data.product_ids)):
        raise HTTPException(404, "one or more products were not found in this tenant")
    for product in products:
        previous = product.service_area
        product.service_area = data.service_area
        await audit(db, actor.tenant_id, "product.service_area_changed", "product", str(product.id),
                    {"from": previous, "to": data.service_area}, str(actor.user_id))
    await db.commit()
    return {"updated": len(products), "service_area": data.service_area}


@router.post("/products/service-area/auto-classify")
async def auto_classify_service_area(assume_all_drugs: bool = Query(default=False),
                                     actor: CurrentActor = Depends(current_actor),
                                     db: AsyncSession = Depends(get_db)):
    """Classify only legacy products that have never been assigned an area.

    A product's category is not its operational workspace.  In particular, a
    pharmacy-category item may intentionally be sold by the Store team, so a
    bulk helper must never overwrite an existing Store/Pharmacy/Lab decision.
    """
    await authorize(db, actor, "catalog.product.update")
    filters = [Product.tenant_id == actor.tenant_id, Product.service_area.is_(None)]
    if not assume_all_drugs:
        filters.append(func.lower(func.coalesce(Product.category, "")).in_([
            "pharmacy", "drug", "drugs", "medicine", "medicines"
        ]))
    result = await db.execute(update(Product).where(*filters).values(service_area="pharmacy"))
    updated = int(result.rowcount or 0)
    await audit(db, actor.tenant_id, "product.service_area_bulk_changed", "product_catalogue",
                str(actor.tenant_id), {"updated": updated, "to": "pharmacy",
                "rule": "unclassified_all_drugs" if assume_all_drugs else "unclassified_category"}, str(actor.user_id))
    await db.commit()
    return {"updated": updated, "service_area": "pharmacy",
            "rule": "unclassified_all_drugs" if assume_all_drugs else "unclassified_category"}


@router.get("/product-categories")
async def list_product_categories(include_inactive: bool = False,
                                  actor: CurrentActor = Depends(current_actor),
                                  db: AsyncSession = Depends(get_db)):
    """Controlled vocabulary for the product-category dropdown."""
    await authorize(db, actor, "catalog.category.read")
    records = await category_register.list_categories(db, actor.tenant_id, include_inactive)
    return [{"id": str(record.id), "name": record.name, "description": record.description,
             "active": record.active} for record in records]


@router.post("/product-categories")
async def create_product_category(data: ProductCategoryCreate,
                                  actor: CurrentActor = Depends(current_actor),
                                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "catalog.category.manage")
    try:
        record = await category_register.create_category(db, actor.tenant_id, {
            "name": data.name, "description": data.description})
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    await audit(db, actor.tenant_id, "product_category.created", "product_category", str(record.id),
                {"name": record.name}, str(actor.user_id))
    await db.commit()
    return {"id": str(record.id), "name": record.name, "description": record.description,
            "active": record.active}


@router.put("/product-categories/{category_id}")
async def update_product_category(category_id: uuid.UUID, data: ProductCategoryUpdate,
                                  actor: CurrentActor = Depends(current_actor),
                                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "catalog.category.manage")
    record = await db.scalar(select(ProductCategory).where(
        ProductCategory.id == category_id, ProductCategory.tenant_id == actor.tenant_id))
    if not record:
        raise HTTPException(404, "category not found")
    values = data.model_dump(exclude_unset=True)
    if "active" in values:
        record.active = values["active"]
    if "description" in values:
        record.description = values["description"]
    await audit(db, actor.tenant_id, "product_category.updated", "product_category", str(record.id),
                values, str(actor.user_id))
    await db.commit()
    return {"id": str(record.id), "name": record.name, "description": record.description,
            "active": record.active}


@router.post("/products/import")
async def import_products(data: ProductImport, db: AsyncSession = Depends(get_db),
                          actor: CurrentActor = Depends(require_permission("catalog.product.create"))):
    """Create a validated batch of product masters from a catalogue import."""
    if actor.tenant_id != data.tenant_id:
        raise HTTPException(403, "tenant access denied")
    if not await db.get(Tenant, data.tenant_id):
        raise HTTPException(404, "tenant not found")

    # The UI submits a large file as independent 500-row batches. Each batch
    # is idempotent, so a connection loss can be retried without duplicating
    # the catalogue. The endpoint also chunks a direct API call to avoid one
    # giant ORM flush.
    prepared: list[dict] = []
    seen_codes: set[str] = set()
    seen_barcodes: set[str] = set()
    duplicate_rows = 0
    for item in data.items:
        values = item.model_dump()
        values["sku"] = supplied_or_generated_sku(values.pop("stock_code"), values["name"])
        values["barcode"] = (values.get("barcode") or "").strip() or None
        if values["reorder_max"] is not None and values["reorder_max"] < values["reorder_level"]:
            raise HTTPException(422, "reorder maximum cannot be less than reorder level")
        if values["sku"] in seen_codes or (values["barcode"] and values["barcode"] in seen_barcodes):
            duplicate_rows += 1
            continue
        seen_codes.add(values["sku"])
        if values["barcode"]:
            seen_barcodes.add(values["barcode"])
        prepared.append(values)

    created = 0
    skipped = duplicate_rows
    for start in range(0, len(prepared), 500):
        batch = prepared[start:start + 500]
        codes = [item["sku"] for item in batch]
        barcodes = [item["barcode"] for item in batch if item["barcode"]]
        existing = set((await db.scalars(select(Product.sku).where(
            Product.tenant_id == actor.tenant_id, Product.sku.in_(codes)))).all())
        existing_barcodes = set((await db.scalars(select(Product.barcode).where(
            Product.tenant_id == actor.tenant_id, Product.barcode.in_(barcodes)))).all()) if barcodes else set()
        new_rows = [item for item in batch if item["sku"] not in existing and (
            not item["barcode"] or item["barcode"] not in existing_barcodes)]
        skipped += len(batch) - len(new_rows)
        if new_rows:
            category_names = {item["category"] for item in new_rows if item.get("category")}
            categories = {name: (await category_register.get_or_create_category(
                db, data.tenant_id, name)).name for name in category_names}
            for item in new_rows:
                if item.get("category"):
                    item["category"] = categories[item["category"]]
            products = [Product(tenant_id=data.tenant_id, pos_enabled=False, **values) for values in new_rows]
            db.add_all(products)
            await db.flush()
            db.add_all([ProductPriceHistory(
                tenant_id=data.tenant_id, product_id=product.id,
                selling_price=product.selling_price, cost_price=product.cost_price,
                reason="Initial imported product price", source_type="catalogue_import",
                changed_by_user_id=actor.user_id,
            ) for product in products])
            created += len(new_rows)
    await audit(db, data.tenant_id, "product.imported", "product_catalogue", "bulk-import",
                {"created": created, "skipped": skipped,
                 "stock_codes": [item["sku"] for item in prepared[:20]]},
                str(actor.user_id))
    await db.commit()
    return {"created": created, "skipped": skipped}


def product_audit_snapshot(product: Product) -> dict:
    return {
        "stock_code": product.sku, "name": product.name,
        "active": product.active, "service_area": product.service_area,
        "category": product.category, "generic_name": product.generic_name,
        "strength": product.strength, "dosage_form": product.dosage_form,
        "unit": product.unit, "controlled": product.controlled,
        "pos_enabled": product.pos_enabled,
        "selling_price": str(product.selling_price), "cost_price": str(product.cost_price),
    }


@router.put("/products/{product_id}")
async def update_product(product_id: uuid.UUID, data: ProductUpdate,
                         actor: CurrentActor = Depends(current_actor),
                         db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "catalog.product.update")
    if data.tenant_id != actor.tenant_id:
        raise HTTPException(403, "tenant access denied")
    product = await db.scalar(select(Product).where(
        Product.id == product_id, Product.tenant_id == actor.tenant_id))
    if not product:
        raise HTTPException(404, "product not found")
    before = product_audit_snapshot(product)
    values = data.model_dump(exclude={"tenant_id", "price_change_reason"}, exclude_unset=True)
    if values.get("barcode") and await db.scalar(select(Product.id).where(
        Product.tenant_id == actor.tenant_id, Product.barcode == values["barcode"], Product.id != product_id)):
        raise HTTPException(409, "barcode already belongs to another product")
    if "category" in values:
        # Updates are the controlled path: the form submits dropdown values,
        # so an unknown category is rejected rather than silently growing the
        # vocabulary. (Bulk imports remain the self-service growth path.)
        if not await category_register.category_exists(db, actor.tenant_id, values["category"]):
            raise HTTPException(422, "unknown product category: choose one from the register")
        values["category"] = category_register.normalize_name(values["category"])
    if "stock_code" in values:
        values["sku"] = supplied_or_generated_sku(values.pop("stock_code"), values.get("name", product.name))
    old_selling_price, old_cost_price = product.selling_price, product.cost_price
    for key, value in values.items():
        setattr(product, key, value)
    if product.reorder_max is not None and product.reorder_max < product.reorder_level:
        raise HTTPException(422, "reorder maximum cannot be less than reorder level")
    if product.selling_price != old_selling_price or product.cost_price != old_cost_price:
        db.add(ProductPriceHistory(
            tenant_id=actor.tenant_id, product_id=product.id,
            selling_price=product.selling_price, cost_price=product.cost_price,
            reason=data.price_change_reason or "Catalogue price update", source_type="catalogue_update",
            changed_by_user_id=actor.user_id,
        ))
    await audit(db, actor.tenant_id, "product.updated", "product", str(product.id),
                product_audit_snapshot(product), str(actor.user_id), before=before,
                reason=data.price_change_reason)
    await db.commit()
    return {"id": str(product.id), "stock_code": product.sku, "name": product.name,
            "active": product.active, "pos_enabled": product.pos_enabled}


@router.get("/products/{product_id}/price-history")
async def product_price_history(product_id: uuid.UUID, limit: int = 25,
                                actor: CurrentActor = Depends(current_actor),
                                db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "catalog.product.read")
    product = await db.scalar(select(Product).where(
        Product.id == product_id, Product.tenant_id == actor.tenant_id))
    if not product:
        raise HTTPException(404, "product not found")
    records = (await db.scalars(select(ProductPriceHistory).where(
        ProductPriceHistory.tenant_id == actor.tenant_id,
        ProductPriceHistory.product_id == product_id,
    ).order_by(ProductPriceHistory.created_at.desc()).limit(max(1, min(limit, 100))))).all()
    return [{"id": str(record.id), "selling_price": str(record.selling_price),
             "cost_price": str(record.cost_price), "reason": record.reason,
             "source_type": record.source_type,
             "created_at": record.created_at.isoformat() if record.created_at else None}
            for record in records]
