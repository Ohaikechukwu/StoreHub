"""Shared password policy for every user-managed credential."""

import re


PASSWORD_MIN_LENGTH = 12
PASSWORD_POLICY_MESSAGE = (
    "password must be at least 12 characters and include uppercase, lowercase, "
    "a number, and a symbol; spaces and common passwords are not allowed"
)

_COMMON_PASSWORDS = {
    "password", "password123", "password123!", "12345678", "123456789",
    "qwerty123", "admin123", "welcome123", "superstoretest2026#",
}


def validate_strong_password(value: str) -> str:
    """Return a password only when it meets the platform credential policy."""
    if len(value) < PASSWORD_MIN_LENGTH or len(value) > 128:
        raise ValueError(PASSWORD_POLICY_MESSAGE)
    if any(character.isspace() for character in value):
        raise ValueError(PASSWORD_POLICY_MESSAGE)
    categories = (
        any(character.islower() for character in value),
        any(character.isupper() for character in value),
        any(character.isdigit() for character in value),
        bool(re.search(r"[^A-Za-z0-9]", value)),
    )
    if not all(categories) or value.casefold() in _COMMON_PASSWORDS:
        raise ValueError(PASSWORD_POLICY_MESSAGE)
    return value
