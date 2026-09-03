"""Add MFA, login lockout, and authentication event tracking."""

from alembic import op
from sqlalchemy import Boolean, Column, DateTime, Integer, String, inspect

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0003_auth_hardening"
down_revision = "0002_security_sync_clinical"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if not inspect(connection).has_table("auth_events"):
        Base.metadata.tables["auth_events"].create(connection)
    columns = {item["name"] for item in inspect(connection).get_columns("users")}
    additions = {
        "mfa_enabled": Column("mfa_enabled", Boolean(), nullable=False, server_default="0"),
        "mfa_secret": Column("mfa_secret", String(64), nullable=True),
        "failed_login_attempts": Column("failed_login_attempts", Integer(), nullable=False,
                                         server_default="0"),
        "locked_until": Column("locked_until", DateTime(timezone=True), nullable=True),
    }
    for name, column in additions.items():
        if name not in columns:
            op.add_column("users", column)
    if connection.dialect.name != "sqlite":
        for name in ("mfa_enabled", "failed_login_attempts"):
            if name not in columns:
                op.alter_column("users", name, server_default=None)


def downgrade() -> None:
    connection = op.get_bind()
    columns = {item["name"] for item in inspect(connection).get_columns("users")}
    for name in ("locked_until", "failed_login_attempts", "mfa_secret", "mfa_enabled"):
        if name in columns:
            op.drop_column("users", name)
    if inspect(connection).has_table("auth_events"):
        Base.metadata.tables["auth_events"].drop(connection)
