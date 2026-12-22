"""Initialise an empty database or upgrade an existing one through Alembic."""

from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.core.config import settings


def _sync_database_url() -> str:
    # SQLAlchemy 2.1 resolves a bare postgresql:// URL to the psycopg (v3)
    # dialect, which is not installed; the sync migration engine must name
    # the pinned psycopg2 driver explicitly.
    return (
        settings.database_url
        .replace("+aiosqlite", "")
        .replace("+asyncpg", "")
        .replace("postgresql://", "postgresql+psycopg2://", 1)
    )


def _alembic_config() -> Config:
    backend_root = Path(__file__).resolve().parents[2]
    config = Config(str(backend_root / "alembic.ini"))
    config.set_main_option("script_location", str(backend_root / "alembic"))
    return config


def initialise_database() -> None:
    """Create or upgrade a schema through the verified Alembic entry point."""
    engine = create_engine(_sync_database_url())
    try:
        config = _alembic_config()
        with engine.connect() as connection:
            has_alembic_history = inspect(connection).has_table("alembic_version")
        if engine.dialect.name == "postgresql" and has_alembic_history:
            with engine.begin() as connection:
                connection.execute(text("""
                    ALTER TABLE alembic_version
                    ALTER COLUMN version_num TYPE VARCHAR(255)
                """))
        command.upgrade(config, "head")
    finally:
        engine.dispose()


if __name__ == "__main__":
    initialise_database()
