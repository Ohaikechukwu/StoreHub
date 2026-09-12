"""Fail closed before connecting integration tests to any database."""

import os
import re

from sqlalchemy.engine import make_url


def postgres_test_url() -> str:
    value = os.getenv("TEST_DATABASE_URL")
    if not value:
        raise ValueError("TEST_DATABASE_URL must explicitly name a disposable test database")
    url = make_url(value)
    name = url.database or ""
    if url.drivername != "postgresql+asyncpg" or not re.fullmatch(
        r"(?:test|tests|test_[a-z0-9_]+|[a-z0-9_]+_tests)", name,
    ):
        raise ValueError("PostgreSQL tests require a database named test_… or …_tests")
    if url.query:
        raise ValueError("PostgreSQL test URLs must not override connection options")
    return value
