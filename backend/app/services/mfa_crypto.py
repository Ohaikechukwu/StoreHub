"""Authenticated encryption for MFA secrets stored in the database."""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings


def _fernet() -> Fernet:
    configured = settings.mfa_encryption_key.strip()
    if not configured:
        if settings.environment == "production":
            raise RuntimeError("MFA_ENCRYPTION_KEY must be configured in production")
        # Development fallback keeps local setup simple. Production must use a
        # separately managed key rather than deriving it from JWT_SECRET.
        configured = base64.urlsafe_b64encode(
            hashlib.sha256(settings.jwt_secret.encode("utf-8")).digest()).decode()
    try:
        return Fernet(configured.encode("utf-8"))
    except (ValueError, TypeError) as error:
        raise RuntimeError("MFA_ENCRYPTION_KEY must be a valid Fernet key") from error


def encrypt_mfa_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode("utf-8")).decode("ascii")


def decrypt_mfa_secret(ciphertext: str | None) -> str | None:
    if not ciphertext:
        return None
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, ValueError) as error:
        raise RuntimeError("stored MFA secret could not be decrypted") from error
