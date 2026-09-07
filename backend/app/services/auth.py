"""Authentication application service for identity and token operations."""

import uuid
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    actor_is_platform_super_admin,
    hash_password,
    issue_token_pair,
    verify_password,
)
from app.models.organization import Tenant
from app.models.rbac import Role
from app.models.security import AuthSession
from app.models.security import AuthEvent
from app.core.config import settings
from app.models.user import TenantMembership, User
from app.services.mfa import verify_totp, verify_totp_replay_safe
from app.services.mfa_crypto import decrypt_mfa_secret


async def authenticate_user(db: AsyncSession, tenant_public_id: uuid.UUID, email: str, password: str,
                            otp: str | None = None, ip_address: str | None = None,
                            platform_console: bool = False):
    tenant = await db.scalar(select(Tenant).where(Tenant.public_id == tenant_public_id))
    user = await db.scalar(select(User).where(User.email == email.lower()))
    membership = await db.scalar(select(TenantMembership).where(
        TenantMembership.tenant_id == tenant.id if tenant else None,
        TenantMembership.user_id == user.id if user else None,
        TenantMembership.active.is_(True))) if tenant and user else None
    platform_membership = None
    if user:
        # Identity-based: the membership must carry the seeded *global*
        # platform Role (by role_id), not merely a role whose name says
        # platform_super_admin — a tenant-local role can share the name.
        candidate = await db.scalar(select(TenantMembership).where(
            TenantMembership.user_id == user.id,
            TenantMembership.role == "platform_super_admin",
            TenantMembership.active.is_(True)))
        if candidate and await actor_is_platform_super_admin(db, candidate):
            platform_membership = candidate
    now = datetime.now(timezone.utc)
    if user and user.locked_until and user.locked_until.replace(tzinfo=timezone.utc) > now:
        await _record_auth_event(db, user, tenant, "login_locked", False, ip_address, "account locked")
        await db.commit()
        raise HTTPException(429, "account temporarily locked")
    password_valid = bool(user and verify_password(password, user.password_hash))
    otp_counter = None
    if user and user.mfa_enabled:
        attributes = dict(user.attributes or {})
        otp_valid, otp_counter = verify_totp_replay_safe(
            decrypt_mfa_secret(user.mfa_secret), otp, attributes.get("mfa_last_used_counter"))
        if otp_valid and otp_counter is not None:
            # Consume the code's time slot so a captured code cannot be
            # replayed inside the drift window.
            attributes["mfa_last_used_counter"] = otp_counter
            user.attributes = attributes
    else:
        otp_valid = bool(user)
    if (not tenant or not user or not user.active or not (membership or platform_membership)
            or (not tenant.active and not platform_membership)
            or not password_valid or not otp_valid):
        if user:
            user.failed_login_attempts += 1
            if user.failed_login_attempts >= settings.login_max_attempts:
                user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            await _record_auth_event(db, user, tenant, "login_failed", False, ip_address,
                                     "invalid credentials or MFA code")
            await db.commit()
        raise HTTPException(401, "invalid credentials")
    # platform_membership was already identity-verified above, so the role
    # string here is backed by the global platform Role row.
    platform_access = platform_membership is not None
    # The global control plane has a distinct sign-in intent.  A normal owner
    # of the Platform tenant may still sign in to its tenant workspace at
    # /t/<tenant-public-id>/login, but never to /a/<tenant-public-id>/login.
    if tenant.slug == "platform" and platform_console and not platform_access:
        await _record_auth_event(
            db, user, tenant, "platform_admin_login_denied", False, ip_address,
            "platform super administrator role required",
        )
        await db.commit()
        # Do not confirm that the Platform tenant's sign-in boundary exists to
        # an otherwise valid but unauthorised account.
        raise HTTPException(404, "not found")
    if platform_access and tenant:
        # A global platform administrator must be able to support any active
        # company.  Materialising this tenant membership keeps token refresh,
        # permission checks, and tenant audit trails consistent with ordinary
        # sessions rather than relying on a special unaudited bypass.
        existing = await db.scalar(select(TenantMembership).where(
            TenantMembership.tenant_id == tenant.id, TenantMembership.user_id == user.id))
        global_role = await db.scalar(select(Role).where(
            Role.tenant_id.is_(None), Role.name == "platform_super_admin", Role.is_global.is_(True)))
        if existing:
            existing.active = True
            existing.role = "platform_super_admin"
            existing.role_id = global_role.id if global_role else platform_membership.role_id
            existing.branch_ids = []
            existing.attributes = {**(existing.attributes or {}), "platform_access": True}
            membership = existing
        else:
            membership = TenantMembership(
                tenant_id=tenant.id,
                user_id=user.id,
                role="platform_super_admin",
                role_id=global_role.id if global_role else platform_membership.role_id,
                branch_ids=[],
                attributes={"platform_access": True},
            )
            db.add(membership)
            await db.flush()
    user.failed_login_attempts = 0
    user.locked_until = None
    await _record_auth_event(
        db, user, tenant,
        "platform_admin_login" if platform_access else "login_succeeded",
        True, ip_address,
        "platform super administrator cross-tenant access" if platform_access else None,
    )
    return user, membership


async def _record_auth_event(db: AsyncSession, user: User | None, tenant: Tenant | None,
                             event_type: str, success: bool, ip_address: str | None,
                             reason: str | None):
    db.add(AuthEvent(user_id=user.id if user else None, tenant_id=tenant.id if tenant else None,
                     event_type=event_type, success=success, ip_address=ip_address,
                     reason=reason))


async def get_active_membership(db: AsyncSession, user_id: uuid.UUID, tenant_id: uuid.UUID):
    membership = await db.scalar(select(TenantMembership).where(
        TenantMembership.user_id == user_id, TenantMembership.tenant_id == tenant_id,
        TenantMembership.active.is_(True)))
    user = await db.get(User, user_id)
    if not user or not user.active or not membership:
        raise HTTPException(401, "inactive user or membership")
    return user, membership


async def change_password(db: AsyncSession, user: User, new_password: str) -> None:
    user.password_hash = hash_password(new_password)
    user.password_must_change = False
    # A password change must evict every existing refresh session: an attacker
    # who already holds a session should not survive the credential rotation.
    await revoke_all_sessions(db, user.id)


async def revoke_all_sessions(db: AsyncSession, user_id: uuid.UUID) -> int:
    result = await db.execute(update(AuthSession).where(
        AuthSession.user_id == user_id,
        AuthSession.revoked_at.is_(None),
    ).values(revoked_at=datetime.now(timezone.utc)))
    return result.rowcount or 0


async def issue_authenticated_session(db: AsyncSession, membership: TenantMembership,
                                      user_id: uuid.UUID, device_id: str | None = None):
    session_id = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_days)
    db.add(AuthSession(user_id=user_id, tenant_id=membership.tenant_id, session_id=session_id,
                       device_id=device_id, expires_at=expires_at))
    await db.flush()
    return issue_token_pair(membership, user_id, session_id)


async def rotate_authenticated_session(db: AsyncSession, membership: TenantMembership,
                                       user_id: uuid.UUID, old_session: AuthSession):
    old_session.revoked_at = datetime.now(timezone.utc)
    tokens = await issue_authenticated_session(db, membership, user_id, old_session.device_id)
    claims_session = await db.scalar(select(AuthSession).where(
        AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > datetime.now(timezone.utc)).order_by(AuthSession.created_at.desc()))
    if claims_session:
        old_session.replaced_by = claims_session.session_id
    return tokens


async def list_sessions(db: AsyncSession, user_id: uuid.UUID, tenant_id: uuid.UUID):
    return list((await db.scalars(select(AuthSession).where(
        AuthSession.user_id == user_id, AuthSession.tenant_id == tenant_id,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > datetime.now(timezone.utc),
    ).order_by(AuthSession.created_at.desc()))).all())


async def revoke_session(db: AsyncSession, session: AuthSession, user_id: uuid.UUID) -> None:
    if session.user_id != user_id:
        raise PermissionError("session does not belong to user")
    session.revoked_at = datetime.now(timezone.utc)


__all__ = ["authenticate_user", "change_password", "get_active_membership",
           "issue_authenticated_session", "list_sessions", "revoke_all_sessions",
           "revoke_session",
           "rotate_authenticated_session",
           "hash_password", "issue_token_pair", "verify_password"]
