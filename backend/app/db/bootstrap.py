"""Initialise an empty database or upgrade an existing one.

The original baseline migration creates ``Base.metadata``.  Because that
metadata naturally evolves with the application, replaying the historical
migration chain on a brand-new database would try to add columns that the
baseline has already created.  A truly empty database is therefore created
from the current metadata and stamped at the current Alembic head.  Databases
which already have Alembic history keep using the normal migration path.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app import models as _models  # noqa: F401 - registers all model metadata
from app.core.config import settings
from app.models.base import Base


def _sync_database_url() -> str:
    return settings.database_url.replace("+aiosqlite", "").replace("+asyncpg", "")


def _alembic_config() -> Config:
    backend_root = Path(__file__).resolve().parents[2]
    config = Config(str(backend_root / "alembic.ini"))
    config.set_main_option("script_location", str(backend_root / "alembic"))
    return config


def initialise_database() -> None:
    """Create a fresh schema or bring a versioned schema to Alembic head."""
    engine = create_engine(_sync_database_url())
    try:
        with engine.connect() as connection:
            has_alembic_history = inspect(connection).has_table("alembic_version")

        config = _alembic_config()
        if has_alembic_history:
            # Some early deployments created alembic_version.version_num as
            # VARCHAR(32); current revision identifiers are intentionally more
            # descriptive and exceed that limit.
            if engine.dialect.name == "postgresql":
                with engine.begin() as connection:
                    connection.execute(text(
                        "ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(255)"
                    ))
            command.upgrade(config, "head")
            return

        Base.metadata.create_all(bind=engine)
        # Fresh databases are created from current metadata then stamped at
        # Alembic head. Keep the PostgreSQL expression index that powers large
        # product catalogue type-ahead in that path as well.
        if engine.dialect.name == "postgresql":
            with engine.begin() as connection:
                connection.execute(text("""
                    CREATE INDEX IF NOT EXISTS ix_products_catalog_search ON products USING GIN (
                        to_tsvector('simple', coalesce(name, '') || ' ' || coalesce(sku, '') || ' ' || coalesce(barcode, ''))
                    )
                """))
        command.stamp(config, "head")
    finally:
        engine.dispose()


if __name__ == "__main__":
    initialise_database()
