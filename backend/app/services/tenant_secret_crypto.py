"""Authenticated encryption for tenant-owned gateway credentials."""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings


def _fernet() -> Fernet:
    configured = settings.tenant_secret_encryption_key.strip()
    if not configured:
        if settings.environment == "production":
            raise RuntimeError("TENANT_SECRET_ENCRYPTION_KEY must be configured in production")
        configured = base64.urlsafe_b64encode(
            hashlib.sha256(f"tenant-secrets:{settings.jwt_secret}".encode("utf-8")).digest()
        ).decode()
    try:
        return Fernet(configured.encode("utf-8"))
    except (ValueError, TypeError) as error:
        raise RuntimeError("TENANT_SECRET_ENCRYPTION_KEY must be a valid Fernet key") from error


def encrypt_tenant_secret(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_tenant_secret(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, ValueError) as error:
        raise RuntimeError("stored tenant secret could not be decrypted") from error
