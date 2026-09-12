"""Existing databases must persist upgrades after inspection opens a transaction."""

from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.core.config import settings


def test_existing_database_upgrade_is_committed_and_repeatable(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'migration-check.db'}"
    monkeypatch.setattr(settings, "database_url", url)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(255) NOT NULL)"))
        connection.execute(
            text("INSERT INTO alembic_version VALUES ('0100_product_category_register')")
        )
        connection.execute(
            text(
                "CREATE TABLE roles (id TEXT PRIMARY KEY, name TEXT, tenant_id TEXT, is_system BOOLEAN, is_global BOOLEAN)"
            )
        )
        connection.execute(text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
        connection.execute(
            text("CREATE TABLE auth_sessions (id TEXT PRIMARY KEY, revoked_at DATETIME)")
        )
        connection.execute(text("INSERT INTO auth_sessions (id) VALUES ('legacy-session')"))
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    try:
        for _ in range(2):
            command.upgrade(config, "0103_security_email_deliveries")
            with engine.connect() as connection:
                assert (
                    connection.scalar(text("SELECT version_num FROM alembic_version"))
                    == "0103_security_email_deliveries"
                )
                assert (
                    connection.scalar(
                        text("SELECT revoked_at FROM auth_sessions WHERE id='legacy-session'")
                    )
                    is not None
                )
                assert inspect(connection).has_table("security_email_deliveries")
                assert "refresh_token_hash" in {
                    col["name"] for col in inspect(connection).get_columns("auth_sessions")
                }
    finally:
        engine.dispose()
