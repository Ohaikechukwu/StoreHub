import pytest

from postgres_safety import postgres_test_url


@pytest.mark.parametrize("url", [None, "postgresql+asyncpg://localhost/superstore",
    "postgresql+asyncpg://localhost/production", "sqlite:///test_db",
    "postgresql+asyncpg://localhost/test_db?database=superstore"])
def test_database_guard_rejects_implicit_or_application_database(monkeypatch, url):
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    if url:
        monkeypatch.setenv("TEST_DATABASE_URL", url)
    with pytest.raises(ValueError):
        postgres_test_url()


def test_database_guard_accepts_explicit_disposable_database(monkeypatch):
    url = "postgresql+asyncpg://localhost/superstore_tests"
    monkeypatch.setenv("TEST_DATABASE_URL", url)
    assert postgres_test_url() == url
