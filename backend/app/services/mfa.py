"""Dependency-free TOTP implementation for authenticator applications."""

import base64
import hashlib
import hmac
import secrets
import struct
import time


def generate_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: str, counter: int) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    key = base64.b32decode(padded, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 1_000_000).zfill(6)


def verify_totp(secret: str | None, code: str | None, window: int = 1) -> bool:
    if not secret or not code or not code.isdigit() or len(code) != 6:
        return False
    counter = int(time.time() // 30)
    return any(hmac.compare_digest(_hotp(secret, counter + offset), code)
               for offset in range(-window, window + 1))


def verify_totp_replay_safe(secret: str | None, code: str | None,
                            last_used_counter: int | None,
                            window: int = 1) -> tuple[bool, int | None]:
    """Verify a TOTP and return (ok, counter_to_record).

    A code is rejected when its 30-second slot is at or before the last
    successfully consumed slot, so a captured code cannot be replayed within
    the drift window. Returns the matched counter on success so callers can
    persist it; ``last_used_counter`` comes from user attributes.
    """
    if not secret or not code or not code.isdigit() or len(code) != 6:
        return False, None
    counter = int(time.time() // 30)
    for offset in range(-window, window + 1):
        candidate = counter + offset
        if candidate <= (last_used_counter or 0):
            continue
        if hmac.compare_digest(_hotp(secret, candidate), code):
            return True, candidate
    return False, None


def otpauth_uri(secret: str, account: str, issuer: str) -> str:
    from urllib.parse import quote
    label = quote(f"{issuer}:{account}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}"
