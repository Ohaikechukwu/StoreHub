"""RBAC/ABAC application service.

This module owns role and permission lifecycle operations. The authorization
evaluator remains in ``core.authorization`` because it is also used by FastAPI
dependencies.
"""

import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.platform_roles import PLATFORM_ROLE_PREFIX, is_trusted_platform_role
from app.core.authorization import (
    authorize,
    condition_matches,
    permission_assignment_active,
    require_permission,
)
from app.models.rbac import MembershipPermission, Permission, Role, RolePermission
from app.models.user import TenantMembership
from app.core.licensing import get_member_modules

ALLOWED_EFFECTS = {"allow", "deny"}
ALLOWED_OPERATORS = {"eq", "neq", "in", "not_in", "contains", "gt", "gte", "lt", "lte", "matches"}
ALLOWED_ROOTS = {"actor", "resource", "request"}


def validate_condition_tree(condition: dict[str, Any]) -> None:
    if not isinstance(condition, dict):
        raise ValueError("ABAC conditions must be objects")
    if "all" in condition or "any" in condition:
        key = "all" if "all" in condition else "any"
        if not isinstance(condition[key], list) or not condition[key]:
            raise ValueError(f"{key} must contain at least one condition")
        for child in condition[key]:
            validate_condition_tree(child)
        return
    field = condition.get("field", "")
    operator = condition.get("op", "eq")
    if not isinstance(field, str) or field.split(".")[0] not in ALLOWED_ROOTS:
        raise ValueError("ABAC field must start with actor, resource, or request")
    if operator not in ALLOWED_OPERATORS:
        raise ValueError(f"unsupported ABAC operator: {operator}")
    if "value" not in condition:
        raise ValueError("ABAC leaf conditions require a value")


def validate_role_name(name: str) -> str:
    normalized = name.strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,79}", normalized):
        raise ValueError("role name must use lowercase letters, numbers, underscores, or hyphens")
    # Reserve the platform namespace: platform privilege is decided by the
    # seeded global Role rows, and a tenant-local role wearing a platform
    # name invites name-vs-identity confusion (and once allowed a tenant
    # owner to mint a fake platform_super_admin).
    if normalized.startswith(PLATFORM_ROLE_PREFIX):
        raise ValueError("role names starting with 'platform_' are reserved")
    return normalized


async def list_roles(db: AsyncSession, tenant_id: uuid.UUID) -> list[Role]:
    return list((await db.scalars(select(Role).where(
        (Role.tenant_id == tenant_id) | (Role.tenant_id.is_(None)),
    ).order_by(Role.name))).all())


async def list_permissions(db: AsyncSession) -> list[Permission]:
    return list((await db.scalars(select(Permission).order_by(Permission.code))).all())


async def get_role_permissions(db: AsyncSession, role: Role) -> list[dict[str, Any]]:
    rows = (await db.execute(select(RolePermission, Permission).join(
        Permission, Permission.id == RolePermission.permission_id).where(
            RolePermission.role_id == role.id).order_by(Permission.code))).all()
    return [{"permission_code": permission.code, "effect": assignment.effect,
            "conditions": assignment.conditions or {}}
            for assignment, permission in rows]


async def get_membership_permissions(
    db: AsyncSession, membership: TenantMembership
) -> list[dict[str, Any]]:
    """Return active direct permission overrides for one tenant membership."""
    rows = (await db.execute(select(MembershipPermission, Permission).join(
        Permission, Permission.id == MembershipPermission.permission_id
    ).where(MembershipPermission.membership_id == membership.id).order_by(Permission.code))).all()
    return [
        {
            "permission_code": permission.code,
            "effect": assignment.effect,
            "conditions": assignment.conditions or {},
            "expires_at": assignment.expires_at.isoformat() if assignment.expires_at else None,
            "source": "user",
        }
        for assignment, permission in rows
        if permission_assignment_active(assignment.expires_at)
    ]


async def get_authorization_context(db: AsyncSession, membership: TenantMembership) -> dict[str, Any]:
    role = None
    if membership.role_id:
        role = await db.get(Role, membership.role_id)
        if role and role.tenant_id not in {None, membership.tenant_id}:
            role = None
    if not role:
        role = await db.scalar(select(Role).where(
            ((Role.tenant_id == membership.tenant_id) | (Role.tenant_id.is_(None))),
            Role.name == membership.role).order_by(Role.tenant_id.is_(None)))
    role_policies = [
        {**item, "source": "role"} for item in await get_role_permissions(db, role)
    ] if role else []
    direct_policies = await get_membership_permissions(db, membership)
    policies = [*role_policies, *direct_policies]
    unconditional_denies = {item["permission_code"] for item in policies
                             if item["effect"] == "deny" and not item["conditions"]}
    return {"role": membership.role, "role_id": str(role.id) if role else None,
            "is_global_role": bool(role and role.is_global),
            "branch_ids": membership.branch_ids or [],
            "membership_attributes": membership.attributes or {},
            "permissions": sorted({item["permission_code"] for item in policies
                                    if item["effect"] == "allow"} - unconditional_denies),
            "denied_permissions": sorted(unconditional_denies),
            "licensed_modules": await get_member_modules(
                db, membership.tenant_id, membership,
                bool(is_trusted_platform_role(role) and role.name == "platform_super_admin")),
            "policies": policies}


async def create_role(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any],
                      allow_global: bool = False) -> Role:
    name = validate_role_name(payload["name"])
    is_global = bool(payload.get("is_global", False))
    if is_global and not allow_global:
        raise PermissionError("only platform administrators can create global roles")
    target_tenant = None if is_global else tenant_id
    if await db.scalar(select(Role).where(Role.tenant_id == target_tenant, Role.name == name)):
        raise ValueError("role already exists")
    codes = list(dict.fromkeys(payload.get("permission_codes", [])))
    if len(codes) > 100:
        raise ValueError("a role cannot contain more than 100 permissions")
    permissions = list((await db.scalars(select(Permission).where(Permission.code.in_(codes)))).all())
    by_code = {item.code: item for item in permissions}
    missing = sorted(set(codes) - set(by_code))
    if missing:
        raise ValueError(f"unknown permissions: {', '.join(missing)}")
    conditions = payload.get("conditions", {})
    for code, tree in conditions.items():
        if code not in by_code:
            raise ValueError(f"condition references unassigned permission: {code}")
        validate_condition_tree(tree)
    role = Role(tenant_id=target_tenant, name=name, description=payload.get("description", ""),
                is_global=is_global, is_system=False)
    db.add(role)
    await db.flush()
    for code in codes:
        db.add(RolePermission(role_id=role.id, permission_id=by_code[code].id,
                              effect="allow", conditions=conditions.get(code, {})))
    return role


async def create_permission(db: AsyncSession, payload: dict[str, Any]) -> Permission:
    code = payload["code"].strip().lower()
    if await db.scalar(select(Permission).where(Permission.code == code)):
        raise ValueError("permission already exists")
    permission = Permission(code=code, description=payload["description"],
                            module=payload.get("module", "custom"),
                            resource=payload.get("resource", "general"),
                            action=payload.get("action", "use"))
    db.add(permission)
    await db.flush()
    return permission


async def replace_role_permissions(db: AsyncSession, role: Role,
                                   assignments: list[dict[str, Any]]) -> None:
    if role.is_system:
        raise ValueError("system roles cannot be modified; create a custom role")
    codes = [item["permission_code"] for item in assignments]
    if len(codes) != len(set(codes)):
        raise ValueError("duplicate permissions are not allowed")
    permissions = list((await db.scalars(select(Permission).where(Permission.code.in_(codes)))).all())
    by_code = {item.code: item for item in permissions}
    missing = sorted(set(codes) - set(by_code))
    if missing:
        raise ValueError(f"unknown permissions: {', '.join(missing)}")
    for item in assignments:
        if item.get("effect", "allow") not in ALLOWED_EFFECTS:
            raise ValueError("permission effect must be allow or deny")
        validate_condition_tree(item.get("conditions", {})) if item.get("conditions") else None
    await db.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
    for item in assignments:
        db.add(RolePermission(role_id=role.id, permission_id=by_code[item["permission_code"]].id,
                              effect=item.get("effect", "allow"),
                              conditions=item.get("conditions", {})))


__all__ = ["authorize", "condition_matches", "create_permission", "create_role",
           "get_authorization_context",
           "get_membership_permissions", "get_role_permissions", "list_permissions", "list_roles", "replace_role_permissions",
           "require_permission", "validate_condition_tree", "validate_role_name"]
