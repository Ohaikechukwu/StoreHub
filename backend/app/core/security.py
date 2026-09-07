import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.request_context import set_audit_actor
from app.db.session import get_db
from app.models.organization import Employee, Tenant
from app.models.rbac import Role
from app.models.security import AuthSession
from app.models.user import TenantMembership, User

password_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
bearer = HTTPBearer(auto_error=False)


@dataclass
class CurrentActor:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    branch_ids: set[uuid.UUID]
    attributes: dict
    membership_attributes: dict
    # True only when the membership's role identity is the seeded global
    # platform Role row — never derivable from the role name string, which a
    # tenant owner can mint for a tenant-local role.
    is_platform_super_admin: bool = False


PLATFORM_ROLE_PREFIX = "platform_"


async def is_global_platform_role(db: AsyncSession, role_id: uuid.UUID | None,
                                  role_name: str | None) -> bool:
    """Whether a membership's role identity is the true global platform role.

    Platform privilege is decided by role *identity* (the seeded global Role
    row with ``is_global`` set), never by the role *name string*: a tenant
    owner could otherwise create a tenant-local role named
    ``platform_super_admin``, self-assign it, and pass name-based checks.
    """
    if not role_id:
        return False
    role = await db.get(Role, role_id)
    return bool(role and role.is_global and role.tenant_id is None
                and role.name == "platform_super_admin")


async def actor_is_platform_super_admin(db: AsyncSession, membership: TenantMembership) -> bool:
    return await is_global_platform_role(db, membership.role_id, membership.role)


def is_tenant_platform_administrator(actor: CurrentActor) -> bool:
    """Whether an actor has full administrative control of their current tenant.

    ``platform_admin`` is deliberately scoped by its TenantMembership.  Only
    ``platform_super_admin`` may materialise a session in another tenant.

    Name-based and intentionally limited to the ordinary ``platform_admin``
    tenant role; platform-super-admin privilege itself must use the
    identity-based ``actor.is_platform_super_admin``.  (Currently unused;
    retained for the documented distinction.)
    """
    return actor.role == "platform_admin"


def hash_password(password: str) -> str:
    return password_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return password_context.verify(password, password_hash)


def issue_token(user_id: uuid.UUID, tenant_id: uuid.UUID, role: str,
                branch_ids: list[str], token_type: str, lifetime: timedelta,
                session_id: str | None = None) -> str:
    now = datetime.now(timezone.utc)
    claims = {"sub": str(user_id), "tenant_id": str(tenant_id), "role": role,
                      "branch_ids": branch_ids, "type": token_type, "iat": now,
                      "exp": now + lifetime}
    if session_id:
        claims["sid"] = session_id
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def issue_token_pair(membership: TenantMembership, user_id: uuid.UUID,
                     session_id: str | None = None) -> dict[str, str]:
    access = issue_token(user_id, membership.tenant_id, membership.role,
                         membership.branch_ids or [], "access",
                         timedelta(minutes=settings.access_token_minutes), session_id)
    refresh = issue_token(user_id, membership.tenant_id, membership.role,
                          membership.branch_ids or [], "refresh",
                         timedelta(days=settings.refresh_token_days), session_id)
    return {"access_token": access, "refresh_token": refresh, "token_type": "bearer"}


async def current_actor(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> CurrentActor:
    if not credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="authentication required")
    try:
        claims = jwt.decode(credentials.credentials, settings.jwt_secret,
                            algorithms=[settings.jwt_algorithm])
        if claims.get("type") != "access":
            raise ValueError("not an access token")
        user_id = uuid.UUID(claims["sub"])
        tenant_id = uuid.UUID(claims["tenant_id"])
        session_id = str(claims.get("sid") or "")
    except (JWTError, KeyError, ValueError, TypeError) as error:
        raise HTTPException(status_code=401, detail="invalid access token") from error
    if session_id:
        # Logout, password resets, and admin revocations all set revoked_at.
        # Without this check a stolen/revoked access token would keep working
        # for up to its full 30-minute TTL.
        session = await db.scalar(select(AuthSession.session_id).where(
            AuthSession.session_id == session_id,
            AuthSession.revoked_at.is_(None),
        ))
        if not session:
            raise HTTPException(status_code=401, detail="session revoked")
    user = await db.get(User, user_id)
    membership = await db.scalar(select(TenantMembership).where(
        TenantMembership.user_id == user_id, TenantMembership.tenant_id == tenant_id,
        TenantMembership.active.is_(True)))
    tenant = await db.get(Tenant, tenant_id)
    platform_privilege = await actor_is_platform_super_admin(db, membership)
    if (not user or not user.active or not tenant or not membership
            or (not tenant.active and not platform_privilege)):
        raise HTTPException(status_code=401, detail="inactive user or membership")
    # An offline-only company is served from its enrolled store-local API.
    # The cloud continues to receive edge replication and permits platform
    # super-admin support, but ordinary tenant sessions must not accidentally
    # bypass the selected local deployment by using the cloud URL directly.
    if (not settings.edge_mode and tenant.operating_mode == "offline"
            and not platform_privilege):
        raise HTTPException(status_code=404, detail="workspace is hosted on its local store node")
    if user.password_must_change and request.url.path != "/api/v1/auth/password":
        raise HTTPException(status_code=403, detail="password change required")
    primary_branch_id = await db.scalar(
        select(Employee.branch_id).where(
            Employee.tenant_id == tenant_id,
            Employee.user_id == user_id,
        ).limit(1)
    )
    set_audit_actor(user_id)
    membership_branch_ids = {uuid.UUID(str(item)) for item in (membership.branch_ids or [])}
    return CurrentActor(user_id=user_id, tenant_id=tenant_id, role=membership.role,
                        branch_ids={primary_branch_id} if primary_branch_id else membership_branch_ids,
                        attributes=user.attributes or {},
                        membership_attributes=membership.attributes or {},
                        is_platform_super_admin=platform_privilege)


def require_roles(*roles: str) -> Callable:
    async def dependency(actor: CurrentActor = Depends(current_actor)) -> CurrentActor:
        if actor.role not in roles:
            raise HTTPException(status_code=403, detail="insufficient permissions")
        return actor
    return dependency


async def require_platform_super_admin(
    actor: CurrentActor = Depends(current_actor),
) -> CurrentActor:
    # Identity-based: resolved in current_actor from the membership's role_id
    # against the global Role row. A tenant-local role that merely *shares the
    # name* does not pass, and neither does an arbitrary role string.
    if not actor.is_platform_super_admin:
        # Platform-control-plane routes are intentionally undiscoverable to
        # ordinary tenant users. Authorisation is still enforced here; the
        # outward response simply does not disclose the resource.
        raise HTTPException(status_code=404, detail="not found")
    return actor


def assert_branch_access(actor: CurrentActor, branch_id: uuid.UUID) -> None:
    if actor.branch_ids and branch_id not in actor.branch_ids:
        raise HTTPException(status_code=403, detail="branch access denied")


async def assert_user_administration_access(db: AsyncSession, actor: CurrentActor) -> None:
    """Only actors holding the user-administration capability may manage staff identities.

    Capability-based (role grants live in the RBAC policy tables), so custom
    roles can be granted staff administration without code changes — and no
    built-in role can be "forgotten" the way `owner` once was here.
    """
    # Imported here: authorization.py imports current_actor from this module,
    # so a module-level import would be circular.
    from app.core.authorization import authorize

    await authorize(db, actor, "users.administer")
