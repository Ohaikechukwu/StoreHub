"""One-shot key rotation: derive old Fernet keys from the old JWT secret,
decrypt every encrypted field, and re-encrypt with the new dedicated keys.

Run inside the api container (or with DATABASE_URL pointing at the same DB)
BEFORE switching the running services to the new JWT secret — the old secret
must still be known to decrypt existing ciphertext. Idempotent per field:
already-non-Fernet MFA secrets and already-re-encrypted values are skipped.

Usage:
    OLD_JWT_SECRET=<old> NEW_MFA_KEY=<key> NEW_TENANT_KEY=<key> \
        python scripts/rotate_keys.py
"""
import asyncio
import base64
import os
import sys

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import text

from app.core.config import settings
from app.db.session import engine


def derived_fernet(secret: str, prefix: str = "") -> Fernet:
    """Mirror the dev fallback derivations in mfa_crypto/tenant_secret_crypto."""
    digest = base64.urlsafe_b64encode(
        __import__("hashlib").sha256(f"{prefix}{secret}".encode("utf-8")).digest())
    return Fernet(digest)


async def main() -> None:
    old_jwt = os.environ["OLD_JWT_SECRET"]
    new_mfa_key = os.environ["NEW_MFA_KEY"].encode()
    new_tenant_key = os.environ["NEW_TENANT_KEY"].encode()
    old_fernet = derived_fernet(old_jwt)
    old_tenant_fernet = derived_fernet(old_jwt, "tenant-secrets:")
    mfa_fernet = Fernet(new_mfa_key)
    tenant_fernet = Fernet(new_tenant_key)

    migrated = {"mfa": 0, "payment_secret": 0, "payment_webhook": 0}
    async with engine.begin() as conn:
        rows = (await conn.execute(text(
            "SELECT id, mfa_secret FROM users "
            "WHERE mfa_secret IS NOT NULL AND mfa_secret <> ''"))).all()
        for user_id, blob in rows:
            try:
                plain = old_fernet.decrypt(blob.encode())
            except InvalidToken:
                continue  # not encrypted with the derived key; leave as-is
            await conn.execute(text(
                "UPDATE users SET mfa_secret = :v WHERE id = :id"),
                {"v": mfa_fernet.encrypt(plain).decode(), "id": user_id})
            migrated["mfa"] += 1

        # tenant payment methods live as JSON under feature_flags.payments
        rows = (await conn.execute(text(
            "SELECT tenant_id, feature_flags FROM tenant_settings "
            "WHERE feature_flags::text LIKE '%gAAAAA%'"))).all()
        for tenant_id, flags in rows:
            changed = False
            methods = (((flags or {}).get("payments") or {}).get("methods")) or []
            for method in methods:
                for field, fernet in (("secret_key", tenant_fernet),
                                      ("webhook_secret", tenant_fernet)):
                    value = method.get(field)
                    if not value:
                        continue
                    try:
                        plain = old_tenant_fernet.decrypt(value.encode())
                    except InvalidToken:
                        continue
                    method[field] = fernet.encrypt(plain).decode()
                    changed = True
                    migrated["payment_secret" if field == "secret_key" else "payment_webhook"] += 1
            if changed:
                await conn.execute(text(
                    "UPDATE tenant_settings SET feature_flags = CAST(:f AS json) "
                    "WHERE tenant_id = :tid"),
                    {"f": __import__("json").dumps(flags), "tid": tenant_id})

    print("migrated:", migrated)
    if any(migrated.values()):
        print("OK — restart services with the new keys now.")


if __name__ == "__main__":
    asyncio.run(main())
