"""Guided stock takes: snapshot events with server-side partial saves."""
import sqlalchemy as sa

from alembic import op

revision = "0117_stock_takes"
down_revision = "0116_po_approval_workflow"
branch_labels = None
depends_on = None


def _has_table(inspector, table: str) -> bool:
    return table in inspector.get_table_names()


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "stock_takes"):
        return
    op.create_table(
        "stock_takes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("branch_id", sa.Uuid(), sa.ForeignKey("branches.id"), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("mode", sa.String(length=10), nullable=False, server_default="open"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="counting"),
        sa.Column("created_by_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("posted_count_id", sa.Uuid(), sa.ForeignKey("stock_counts.id"), nullable=True),
        sa.Column("notes", sa.String(length=500), nullable=True),
    )
    op.create_index("ix_stock_takes_tenant_id", "stock_takes", ["tenant_id"])
    op.create_index("ix_stock_takes_branch_id", "stock_takes", ["branch_id"])
    op.create_index("ix_stock_takes_status", "stock_takes", ["status"])
    op.create_index("ix_stock_takes_posted_count_id", "stock_takes", ["posted_count_id"])
    op.create_table(
        "stock_take_lines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("stock_take_id", sa.Uuid(), sa.ForeignKey("stock_takes.id"), nullable=False),
        sa.Column("product_id", sa.Uuid(), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("expected_snapshot", sa.Numeric(14, 3), nullable=False),
        sa.Column("counted_quantity", sa.Numeric(14, 3), nullable=True),
        sa.Column("counted_by_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("counted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("skipped", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("notes", sa.String(length=240), nullable=True),
    )
    op.create_index("ix_stock_take_lines_stock_take_id", "stock_take_lines", ["stock_take_id"])
    op.create_index("ix_stock_take_lines_product_id", "stock_take_lines", ["product_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "stock_take_lines"):
        op.drop_index("ix_stock_take_lines_product_id", table_name="stock_take_lines")
        op.drop_index("ix_stock_take_lines_stock_take_id", table_name="stock_take_lines")
        op.drop_table("stock_take_lines")
    if _has_table(inspector, "stock_takes"):
        for index in ("ix_stock_takes_posted_count_id", "ix_stock_takes_status",
                      "ix_stock_takes_branch_id", "ix_stock_takes_tenant_id"):
            op.drop_index(index, table_name="stock_takes")
        op.drop_table("stock_takes")
