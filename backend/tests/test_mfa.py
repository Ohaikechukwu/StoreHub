import time

from app.services.mfa import _hotp, generate_secret, otpauth_uri, verify_totp, verify_totp_replay_safe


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


def test_replay_safe_verification_consumes_the_code_slot():
    secret = generate_secret()
    counter = int(time.time() // 30)
    code = _hotp(secret, counter)

    ok, used = verify_totp_replay_safe(secret, code, None)
    assert ok and used == counter

    # The same code cannot be accepted again within the drift window.
    ok_again, _used_again = verify_totp_replay_safe(secret, code, used)
    assert not ok_again

    # A code from the *next* slot still verifies (clock drift forward).
    ok_next, used_next = verify_totp_replay_safe(secret, _hotp(secret, counter + 1), used)
    assert ok_next and used_next == counter + 1


def test_first_use_with_no_recorded_counter_is_accepted():
    secret = generate_secret()
    code = _hotp(secret, int(time.time() // 30))
    ok, used = verify_totp_replay_safe(secret, code, None)
    assert ok and used is not None
