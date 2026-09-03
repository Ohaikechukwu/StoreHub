from app.core.rate_limit import rate_limit_bucket


def test_only_credential_and_security_token_routes_use_the_strict_limit():
    assert rate_limit_bucket("/api/v1/auth/login") == ("/api/v1/auth/login", True)
    assert rate_limit_bucket("/api/v1/auth/password/reset") == (
        "/api/v1/auth/password/reset",
        True,
    )

    # Normal workspace boot calls no longer enter the strict login bucket.
    assert rate_limit_bucket("/api/v1/auth/me") == ("/api/v1/auth/me", False)
    assert rate_limit_bucket("/api/v1/auth/me/authorization") == (
        "/api/v1/auth/me",
        False,
    )
