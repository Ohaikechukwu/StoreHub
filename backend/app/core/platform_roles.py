"""Trusted identities for the platform control plane.

Role names are tenant-controlled data. The helpers in this module are the
only place where a role name may confer platform authority: the membership
must point at a seeded, immutable global role row as well.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.rbac import Role
from app.models.user import TenantMembership


PLATFORM_ROLE_PREFIX = "platform_"
TRUSTED_PLATFORM_ROLES = frozenset({
    "platform_super_admin",
    "platform_admin",
    "platform_support",
})


def is_trusted_platform_role(role: Role | None) -> bool:
    """Return whether ``role`` is a seeded platform-control-plane role."""
    return bool(
        role
        and role.is_system
        and role.is_global
        and role.tenant_id is None
        and role.name in TRUSTED_PLATFORM_ROLES
    )


async def trusted_platform_role(
    db: AsyncSession, membership: TenantMembership | None,
) -> str | None:
    """Resolve the trusted platform role for a membership, if it has one.

    A membership's mirrored ``role`` string is deliberately not consulted.
    This fails closed for legacy rows with no role ID and for injected or
    attacker-created global look-alikes.
    """
    if not membership or not membership.role_id:
        return None
    role = await db.get(Role, uuid.UUID(str(membership.role_id)))
    return role.name if is_trusted_platform_role(role) else None
