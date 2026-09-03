"""Add AP/AR source metadata and settlement allocations.

Revision ID: 0041
Revises: 0040
"""
from alembic import op
import sqlalchemy as sa
from app.models.base import Base

revision = "0041_ledger_subledger_extensions"
down_revision = "0040_robust_accounting_and_nigeria_payroll"
branch_labels = None
depends_on = None


def _has_column(inspector, table, column):
    return column in {c["name"] for c in inspector.get_columns(table)}


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table in ("payables", "receivables"):
        if table not in inspector.get_table_names():
            continue
        with op.batch_alter_table(table) as batch:
            if not _has_column(inspector, table, "branch_id"):
                batch.add_column(sa.Column("branch_id", sa.Uuid(), nullable=True))
            if not _has_column(inspector, table, "due_date"):
                batch.add_column(sa.Column("due_date", sa.Date(), nullable=True))
            if not _has_column(inspector, table, "source_type"):
                batch.add_column(sa.Column("source_type", sa.String(length=40), nullable=True))
            if not _has_column(inspector, table, "source_id"):
                batch.add_column(sa.Column("source_id", sa.Uuid(), nullable=True))
            if not _has_column(inspector, table, "source_journal_entry_id"):
                batch.add_column(sa.Column("source_journal_entry_id", sa.Uuid(), nullable=True))

    if "ledger_settlements" not in inspector.get_table_names():
        Base.metadata.tables["ledger_settlements"].create(bind)


def downgrade():
    op.drop_table("ledger_settlements")
    for table in ("payables", "receivables"):
        with op.batch_alter_table(table) as batch:
            for column in ("source_journal_entry_id", "source_id", "source_type", "due_date", "branch_id"):
                batch.drop_column(column)
