import time

from app.services.mfa import _hotp, generate_secret, otpauth_uri, verify_totp


def test_totp_secret_and_current_code_validate():
    secret = generate_secret()
    code = _hotp(secret, int(time.time() // 30))
    assert verify_totp(secret, code)
    assert not verify_totp(secret, "000000" if code != "000000" else "111111")


def test_totp_uri_contains_account_and_issuer():
    uri = otpauth_uri("ABC123", "owner@example.com", "Superstore Health Suite")
    assert uri.startswith("otpauth://totp/")
    assert "secret=ABC123" in uri
    assert "issuer=Superstore%20Health%20Suite" in uri
