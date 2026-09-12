"""Index journal_lines.account_id for ledger report joins.

PostgreSQL does not index foreign-key columns automatically. Account totals,
general-ledger runs, bank matching, and the refund split all join or filter
journal lines by account, so the index matters on large ledgers.
"""
import sqlalchemy as sa
from alembic import op

revision = "0105_journal_line_account_index"
down_revision = "0104_sync_delivery_order"
branch_labels = None
depends_on = None


def _has_index(inspector, table: str, name: str) -> bool:
    return name in {index["name"] for index in inspector.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "journal_lines" in inspector.get_table_names() and not _has_index(
        inspector, "journal_lines", "ix_journal_lines_account_id"
    ):
        op.create_index("ix_journal_lines_account_id", "journal_lines", ["account_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _has_index(inspector, "journal_lines", "ix_journal_lines_account_id"):
        op.drop_index("ix_journal_lines_account_id", table_name="journal_lines")
