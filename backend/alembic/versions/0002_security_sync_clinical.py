"""Add security sessions, synchronization, and clinical tables."""

from alembic import op
from sqlalchemy import Boolean, Column, Integer, Text, inspect

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0002_security_sync_clinical"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

NEW_TABLES = (
    "patients", "encounters", "prescriptions", "prescription_lines", "dispenses",
    "dispense_lines", "security_tokens", "auth_sessions", "sync_devices",
    "sync_outbox", "sync_conflicts",
)


def upgrade() -> None:
    connection = op.get_bind()
    inspector = inspect(connection)
    for table_name in NEW_TABLES:
        if not inspector.has_table(table_name):
            Base.metadata.tables[table_name].create(connection)

    existing_user_columns = {item["name"] for item in inspect(connection).get_columns("users")}
    if "email_verified" not in existing_user_columns:
        op.add_column("users", Column("email_verified", Boolean(), nullable=False, server_default="0"))
        if connection.dialect.name != "sqlite":
            op.alter_column("users", "email_verified", server_default=None)

    existing_command_columns = {item["name"] for item in inspect(connection).get_columns("sync_commands")}
    additions = {
        "attempts": Column("attempts", Integer(), nullable=False, server_default="0"),
        "next_retry_at": Column("next_retry_at", Base.metadata.tables["sync_commands"].c.next_retry_at.type,
                                nullable=True),
        "last_error": Column("last_error", Text(), nullable=True),
        "dead_lettered": Column("dead_lettered", Boolean(), nullable=False, server_default="0"),
    }
    for name, column in additions.items():
        if name not in existing_command_columns:
            op.add_column("sync_commands", column)
    if "attempts" not in existing_command_columns and connection.dialect.name != "sqlite":
        op.alter_column("sync_commands", "attempts", server_default=None)
    if "dead_lettered" not in existing_command_columns and connection.dialect.name != "sqlite":
        op.alter_column("sync_commands", "dead_lettered", server_default=None)


def downgrade() -> None:
    connection = op.get_bind()
    inspector = inspect(connection)
    for name in ("dead_lettered", "last_error", "next_retry_at", "attempts"):
        if name in {item["name"] for item in inspector.get_columns("sync_commands")}:
            op.drop_column("sync_commands", name)
    if "email_verified" in {item["name"] for item in inspector.get_columns("users")}:
        op.drop_column("users", "email_verified")
    for table_name in reversed(NEW_TABLES):
        if inspect(connection).has_table(table_name):
            Base.metadata.tables[table_name].drop(connection)
