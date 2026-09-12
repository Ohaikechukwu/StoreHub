"""Manual journals may not reuse a (tenant, reference) pair.

L4 remediation: reference_type/reference_id on manual journals are free-form
traceability fields; a partial unique index keeps them traceable without
constraining operational journals, which legitimately repeat references
(e.g. several receipts against one purchase order).
"""
import sqlalchemy as sa
from alembic import op

revision = "0107_manual_journal_reference_unique"
down_revision = "0106_wallet_liability_account"
branch_labels = None
depends_on = None

INDEX_NAME = "uq_manual_journal_reference"
MANUAL_WHERE = sa.text("reference_type = 'manual'")


def _has_index(inspector, table: str, name: str) -> bool:
    return name in {index["name"] for index in inspector.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "journal_entries" not in inspector.get_table_names():
        return
    if _has_index(inspector, "journal_entries", INDEX_NAME):
        return
    op.create_index(
        INDEX_NAME,
        "journal_entries",
        ["tenant_id", "reference_type", "reference_id"],
        unique=True,
        sqlite_where=MANUAL_WHERE,
        postgresql_where=MANUAL_WHERE,
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _has_index(inspector, "journal_entries", INDEX_NAME):
        op.drop_index(INDEX_NAME, table_name="journal_entries")
