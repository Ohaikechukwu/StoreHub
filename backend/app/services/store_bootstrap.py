"""Apply the cloud's safe operational reference snapshot to a store-local node."""

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import create_default_roles
from app.models.catalog import Product
from app.models.hospital import Bed, DiagnosticTest, Ward
from app.models.inventory import ProductBatch, StockBalance
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.purchasing import Supplier
from app.models.sales import CashPoint
from app.models.user import TenantMembership, User


async def apply_bootstrap(db: AsyncSession, snapshot: dict[str, Any]) -> None:
    """Populate an empty node; never overwrite live store data."""
    tenant_data = snapshot["tenant"]
    tenant_id = uuid.UUID(tenant_data["id"])
    existing = await db.get(Tenant, tenant_id)
    other_tenant = await db.scalar(select(Tenant.id).where(Tenant.id != tenant_id).limit(1))
    if other_tenant:
        raise ValueError("a store node database may contain only its enrolled tenant")
    if existing:
        return
    tenant = Tenant(id=tenant_id, name=tenant_data["name"], slug=tenant_data["slug"],
                    currency=tenant_data["currency"], active=tenant_data["active"],
                    licensed_modules=tenant_data.get("licensed_modules") or [],
                    cash_point_limit=tenant_data.get("cash_point_limit", 0))
    db.add(tenant)
    settings_data = snapshot.get("settings") or {}
    db.add(TenantSettings(tenant_id=tenant_id, brand_name=settings_data.get("brand_name") or tenant.name,
                          primary_color=settings_data.get("primary_color", "#2563eb"),
                          secondary_color=settings_data.get("secondary_color", "#0f172a"),
                          timezone=settings_data.get("timezone", "Africa/Lagos"),
                          enabled_modules=settings_data.get("enabled_modules") or [],
                          feature_flags=settings_data.get("feature_flags") or {}))
    for item in snapshot.get("branches", []):
        db.add(Branch(id=uuid.UUID(item["id"]), tenant_id=tenant_id, name=item["name"],
                      code=item["code"], active=item["active"]))
    await db.flush()
    roles = await create_default_roles(db, tenant_id)
    for item in snapshot.get("users", []):
        user_id = uuid.UUID(item["id"])
        db.add(User(id=user_id, email=item["email"], full_name=item["full_name"],
                    password_hash=item["password_hash"], attributes=item.get("user_attributes") or {},
                    password_must_change=item.get("password_must_change", False),
                    # MFA secrets are intentionally not copied to a store node.
                    mfa_enabled=False, active=item["active"]))
        role_name = item["role"]
        db.add(TenantMembership(tenant_id=tenant_id, user_id=user_id, role=role_name,
                                role_id=roles.get(role_name).id if role_name in roles else None,
                                branch_ids=item.get("branch_ids") or [],
                                attributes=item.get("attributes") or {}, active=True))
    for item in snapshot.get("products", []):
        db.add(Product(id=uuid.UUID(item["id"]), tenant_id=tenant_id, sku=item["sku"],
                       barcode=item.get("barcode"), name=item["name"], manufacturer=item.get("manufacturer"),
                       category=item.get("category", "general"), service_area=item.get("service_area", "store"),
                       unit=item.get("unit", "unit"), selling_price=Decimal(item["selling_price"]),
                       cost_price=Decimal(item["cost_price"]), reorder_level=item.get("reorder_level", 0),
                       active=item.get("active", True), pos_enabled=item.get("pos_enabled", False)))
    for item in snapshot.get("suppliers", []):
        db.add(Supplier(id=uuid.UUID(item["id"]), tenant_id=tenant_id, name=item["name"], code=item["code"],
                        contact_name=item.get("contact_name"), phone=item.get("phone"), email=item.get("email"),
                        payment_terms_days=item.get("payment_terms_days", 0), active=item.get("active", True)))
    for item in snapshot.get("cash_points", []):
        db.add(CashPoint(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                         branch_id=uuid.UUID(item["branch_id"]), number=item["number"], active=item["active"]))
    for item in snapshot.get("stock_balances", []):
        db.add(StockBalance(tenant_id=tenant_id, branch_id=uuid.UUID(item["branch_id"]),
                            product_id=uuid.UUID(item["product_id"]), quantity=Decimal(item["quantity"])))
    for item in snapshot.get("product_batches", []):
        db.add(ProductBatch(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                            branch_id=uuid.UUID(item["branch_id"]), product_id=uuid.UUID(item["product_id"]),
                            batch_number=item["batch_number"],
                            expiry_date=date.fromisoformat(item["expiry_date"]) if item.get("expiry_date") else None,
                            quantity=Decimal(item["quantity"]), unit_cost=Decimal(item["unit_cost"])))
    for item in snapshot.get("wards", []):
        db.add(Ward(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                    branch_id=uuid.UUID(item["branch_id"]), name=item["name"],
                    ward_type=item.get("ward_type", "general"), active=item.get("active", True)))
    for item in snapshot.get("beds", []):
        db.add(Bed(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                   ward_id=uuid.UUID(item["ward_id"]), bed_number=item["bed_number"],
                   status=item.get("status", "available")))
    for item in snapshot.get("diagnostic_tests", []):
        db.add(DiagnosticTest(
            id=uuid.UUID(item["id"]), tenant_id=tenant_id, code=item["code"], name=item["name"],
            department="laboratory", specimen_type=item.get("specimen_type"),
            standard_price=Decimal(item["standard_price"]), turnaround_hours=item.get("turnaround_hours"),
            result_template=item.get("result_template"), active=item.get("active", True),
        ))
    await db.flush()


async def refresh_reference_data(db: AsyncSession, snapshot: dict[str, Any]) -> None:
    """Upsert cloud-owned reference data without touching local transactions.

    Stock balances, product batches, cash sessions, and sales remain local until
    their individual transactional commands have been sent and acknowledged.
    """
    tenant_data = snapshot["tenant"]
    tenant_id = uuid.UUID(tenant_data["id"])
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        await apply_bootstrap(db, snapshot)
        return
    tenant.name = tenant_data["name"]
    tenant.slug = tenant_data["slug"]
    tenant.currency = tenant_data["currency"]
    tenant.active = tenant_data["active"]
    tenant.licensed_modules = tenant_data.get("licensed_modules") or []
    tenant.cash_point_limit = tenant_data.get("cash_point_limit", 0)

    settings_data = snapshot.get("settings") or {}
    tenant_settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
    if not tenant_settings:
        tenant_settings = TenantSettings(tenant_id=tenant_id)
        db.add(tenant_settings)
    tenant_settings.brand_name = settings_data.get("brand_name") or tenant.name
    tenant_settings.primary_color = settings_data.get("primary_color", "#2563eb")
    tenant_settings.secondary_color = settings_data.get("secondary_color", "#0f172a")
    tenant_settings.timezone = settings_data.get("timezone", "Africa/Lagos")
    tenant_settings.enabled_modules = settings_data.get("enabled_modules") or []
    tenant_settings.feature_flags = settings_data.get("feature_flags") or {}

    for item in snapshot.get("branches", []):
        branch = await db.get(Branch, uuid.UUID(item["id"]))
        if not branch:
            branch = Branch(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                            name=item["name"], code=item["code"], active=item["active"])
            db.add(branch)
        else:
            branch.name, branch.code, branch.active = item["name"], item["code"], item["active"]

    roles = await create_default_roles(db, tenant_id)
    snapshot_user_ids = {uuid.UUID(item["id"]) for item in snapshot.get("users", [])}
    local_memberships = (await db.scalars(select(TenantMembership).where(
        TenantMembership.tenant_id == tenant_id))).all()
    for local_membership in local_memberships:
        if local_membership.user_id not in snapshot_user_ids:
            local_membership.active = False
    for item in snapshot.get("users", []):
        user_id = uuid.UUID(item["id"])
        user = await db.get(User, user_id)
        if not user:
            user = User(id=user_id, email=item["email"], full_name=item["full_name"],
                        password_hash=item["password_hash"])
            db.add(user)
        user.email, user.full_name = item["email"], item["full_name"]
        user.password_hash = item["password_hash"]
        user.attributes = item.get("user_attributes") or {}
        user.password_must_change = item.get("password_must_change", False)
        user.active = item["active"]
        membership = await db.scalar(select(TenantMembership).where(
            TenantMembership.tenant_id == tenant_id, TenantMembership.user_id == user_id))
        if not membership:
            membership = TenantMembership(tenant_id=tenant_id, user_id=user_id)
            db.add(membership)
        role_name = item["role"]
        membership.role = role_name
        membership.role_id = roles.get(role_name).id if role_name in roles else None
        membership.branch_ids = item.get("branch_ids") or []
        membership.attributes = item.get("attributes") or {}
        membership.active = True

    for item in snapshot.get("products", []):
        product_id = uuid.UUID(item["id"])
        product = await db.get(Product, product_id)
        if not product:
            product = Product(id=product_id, tenant_id=tenant_id, sku=item["sku"], name=item["name"],
                              selling_price=Decimal(item["selling_price"]),
                              cost_price=Decimal(item["cost_price"]))
            db.add(product)
        product.sku, product.barcode, product.name = item["sku"], item.get("barcode"), item["name"]
        product.manufacturer = item.get("manufacturer")
        product.category, product.service_area, product.unit = (item.get("category", "general"),
                                                                  item.get("service_area", "store"),
                                                                  item.get("unit", "unit"))
        product.selling_price, product.cost_price = Decimal(item["selling_price"]), Decimal(item["cost_price"])
        product.reorder_level, product.active, product.pos_enabled = (
            item.get("reorder_level", 0), item.get("active", True), item.get("pos_enabled", False))

    for item in snapshot.get("suppliers", []):
        supplier = await db.get(Supplier, uuid.UUID(item["id"]))
        if not supplier:
            supplier = Supplier(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                                name=item["name"], code=item["code"])
            db.add(supplier)
        supplier.name, supplier.code = item["name"], item["code"]
        supplier.contact_name, supplier.phone, supplier.email = (
            item.get("contact_name"), item.get("phone"), item.get("email"))
        supplier.payment_terms_days = item.get("payment_terms_days", 0)
        supplier.active = item.get("active", True)

    for item in snapshot.get("cash_points", []):
        point = await db.get(CashPoint, uuid.UUID(item["id"]))
        if not point:
            point = CashPoint(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                              branch_id=uuid.UUID(item["branch_id"]), number=item["number"],
                              active=item["active"])
            db.add(point)
        else:
            point.branch_id, point.number, point.active = (uuid.UUID(item["branch_id"]),
                                                            item["number"], item["active"])

    for item in snapshot.get("wards", []):
        ward = await db.get(Ward, uuid.UUID(item["id"]))
        if not ward:
            ward = Ward(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                        branch_id=uuid.UUID(item["branch_id"]), name=item["name"])
            db.add(ward)
        ward.branch_id, ward.name = uuid.UUID(item["branch_id"]), item["name"]
        ward.ward_type, ward.active = item.get("ward_type", "general"), item.get("active", True)

    for item in snapshot.get("beds", []):
        bed = await db.get(Bed, uuid.UUID(item["id"]))
        if not bed:
            bed = Bed(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                      ward_id=uuid.UUID(item["ward_id"]), bed_number=item["bed_number"])
            db.add(bed)
        # Bed occupancy is transactional state.  A refresh may introduce a new
        # bed or rename it, but must not overwrite a local admission's status.
        bed.ward_id, bed.bed_number = uuid.UUID(item["ward_id"]), item["bed_number"]
        if bed.status == "available":
            bed.status = item.get("status", "available")
    for item in snapshot.get("diagnostic_tests", []):
        test = await db.get(DiagnosticTest, uuid.UUID(item["id"]))
        if not test:
            test = DiagnosticTest(id=uuid.UUID(item["id"]), tenant_id=tenant_id,
                                  code=item["code"], name=item["name"])
            db.add(test)
        test.code, test.name, test.department = item["code"], item["name"], "laboratory"
        test.specimen_type = item.get("specimen_type")
        test.standard_price = Decimal(item["standard_price"])
        test.turnaround_hours, test.result_template = item.get("turnaround_hours"), item.get("result_template")
        test.active = item.get("active", True)
    await db.flush()
