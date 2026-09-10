import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.security import SecurityToken
from app.models.security import SecurityEmailDelivery
from app.models.user import User
from app.services.auth import hash_password, revoke_all_sessions
from app.services.tenant_secret_crypto import encrypt_tenant_secret

TOKEN_LIFETIMES = {
    "password_reset": timedelta(hours=1),
    "email_verification": timedelta(days=2),
    "portal_activation": timedelta(days=2),
}


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def issue_security_token(db: AsyncSession, user: User, purpose: str) -> str:
    if purpose not in TOKEN_LIFETIMES:
        raise ValueError("unsupported security token purpose")
    outstanding = (await db.scalars(select(SecurityToken).where(
        SecurityToken.user_id == user.id, SecurityToken.purpose == purpose,
        SecurityToken.consumed_at.is_(None)))).all()
    now = datetime.now(timezone.utc)
    for record in outstanding:
        record.consumed_at = now
    token = secrets.token_urlsafe(48)
    db.add(SecurityToken(user_id=user.id, purpose=purpose, token_hash=_hash_token(token),
                         expires_at=now + TOKEN_LIFETIMES[purpose]))
    await db.flush()
    return token


async def queue_security_email(db: AsyncSession, user: User, purpose: str, url: str) -> SecurityEmailDelivery:
    """Queue one encrypted recovery email in the caller's transaction."""
    if purpose not in {"password_reset", "email_verification"}:
        raise ValueError("unsupported security email purpose")
    delivery = SecurityEmailDelivery(
        user_id=user.id,
        purpose=purpose,
        payload_ciphertext=encrypt_tenant_secret(url),
        status="queued",
    )
    db.add(delivery)
    await db.flush()
    return delivery


async def consume_security_token(db: AsyncSession, token: str, purpose: str) -> User | None:
    record = await db.scalar(select(SecurityToken).where(
        SecurityToken.token_hash == _hash_token(token), SecurityToken.purpose == purpose,
        SecurityToken.consumed_at.is_(None)))
    now = datetime.now(timezone.utc)
    if not record or record.expires_at.replace(tzinfo=timezone.utc) <= now:
        return None
    record.consumed_at = now
    user = await db.get(User, record.user_id)
    return user


async def reset_password(db: AsyncSession, user: User, new_password: str) -> None:
    user.password_hash = hash_password(new_password)
    user.password_must_change = False
    # A reset proves control of the email, so evict any session the attacker
    # (or a forgotten-device holder) may still be using.
    await revoke_all_sessions(db, user.id)


async def verify_email(db: AsyncSession, user: User) -> None:
    user.email_verified = True
