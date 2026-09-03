"""Add fiscal periods, journal approvals, payables, and receivables."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0006_accounting_completion"
down_revision = "0005_store_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    for name in ("fiscal_periods", "payables", "receivables"):
        if not inspector.has_table(name):
            Base.metadata.tables[name].create(connection)
    columns = {item["name"] for item in sa.inspect(connection).get_columns("journal_entries")}
    additions = {
        "approval_status": sa.Column("approval_status", sa.String(20), nullable=False,
                                      server_default="approved"),
        "approved_by": sa.Column("approved_by", sa.Uuid(), nullable=True),
        "period_id": sa.Column("period_id", sa.Uuid(), nullable=True),
    }
    for name, column in additions.items():
        if name not in columns:
            op.add_column("journal_entries", column)
    if "approval_status" not in columns and connection.dialect.name != "sqlite":
        op.alter_column("journal_entries", "approval_status", server_default=None)
    if "approved_by" not in columns and connection.dialect.name != "sqlite":
        op.create_foreign_key("fk_journal_entries_approved_by", "journal_entries", "users",
                              ["approved_by"], ["id"])
    if "period_id" not in columns and connection.dialect.name != "sqlite":
        op.create_foreign_key("fk_journal_entries_period_id", "journal_entries", "fiscal_periods",
                              ["period_id"], ["id"])


def downgrade() -> None:
    connection = op.get_bind()
    columns = {item["name"] for item in sa.inspect(connection).get_columns("journal_entries")}
    if "period_id" in columns and connection.dialect.name != "sqlite":
        op.drop_constraint("fk_journal_entries_period_id", "journal_entries", type_="foreignkey")
        op.drop_column("journal_entries", "period_id")
    if "approved_by" in columns and connection.dialect.name != "sqlite":
        op.drop_constraint("fk_journal_entries_approved_by", "journal_entries", type_="foreignkey")
        op.drop_column("journal_entries", "approved_by")
    if "approval_status" in columns:
        op.drop_column("journal_entries", "approval_status")
    for name in ("receivables", "payables", "fiscal_periods"):
        if sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].drop(connection)
