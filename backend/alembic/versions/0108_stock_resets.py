"""Platform stock resets: document header for super-admin stock zeroing.

Movements and journals reference the reset document through the existing
reference_type/reference_id columns, so only the header table is new.
"""
import sqlalchemy as sa

from alembic import op

revision = "0108_stock_resets"
down_revision = "0107_manual_journal_reference_unique"
branch_labels = None
depends_on = None


def _has_table(inspector, table: str) -> bool:
    return table in inspector.get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _has_table(inspector, "stock_resets"):
        return
    op.create_table(
        "stock_resets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("branch_id", sa.Uuid(), sa.ForeignKey("branches.id"), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="posted"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("products_affected", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_value", sa.Numeric(14, 2), nullable=False, server_default="0"),
    )
    op.create_index("ix_stock_resets_tenant_id", "stock_resets", ["tenant_id"])
    op.create_index("ix_stock_resets_branch_id", "stock_resets", ["branch_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _has_table(inspector, "stock_resets"):
        op.drop_table("stock_resets")
