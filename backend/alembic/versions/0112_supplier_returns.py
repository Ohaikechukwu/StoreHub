"""Supplier returns: goods returned to suppliers with debit-note accounting."""
import sqlalchemy as sa

from alembic import op

revision = "0112_supplier_returns"
down_revision = "0111_customer_credit_limits"
branch_labels = None
depends_on = None


def _has_table(inspector, table: str) -> bool:
    return table in inspector.get_table_names()


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "supplier_returns"):
        return
    op.create_table(
        "supplier_returns",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("branch_id", sa.Uuid(), sa.ForeignKey("branches.id"), nullable=False),
        sa.Column("supplier_id", sa.Uuid(), sa.ForeignKey("suppliers.id"), nullable=False),
        sa.Column("return_number", sa.String(length=80), nullable=False, unique=True),
        sa.Column("refund_method", sa.String(length=30), nullable=False, server_default="credit_note"),
        sa.Column("reason", sa.String(length=240), nullable=False),
        sa.Column("total", sa.Numeric(14, 2), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="posted"),
    )
    op.create_index("ix_supplier_returns_tenant_id", "supplier_returns", ["tenant_id"])
    op.create_index("ix_supplier_returns_branch_id", "supplier_returns", ["branch_id"])
    op.create_index("ix_supplier_returns_supplier_id", "supplier_returns", ["supplier_id"])
    op.create_table(
        "supplier_return_lines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("supplier_return_id", sa.Uuid(), sa.ForeignKey("supplier_returns.id"), nullable=False),
        sa.Column("product_id", sa.Uuid(), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 3), nullable=False),
        sa.Column("unit_cost", sa.Numeric(14, 2), nullable=False),
        sa.Column("line_total", sa.Numeric(14, 2), nullable=False),
    )
    op.create_index("ix_supplier_return_lines_supplier_return_id", "supplier_return_lines",
                    ["supplier_return_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "supplier_return_lines"):
        op.drop_index("ix_supplier_return_lines_supplier_return_id", table_name="supplier_return_lines")
        op.drop_table("supplier_return_lines")
    if _has_table(inspector, "supplier_returns"):
        op.drop_index("ix_supplier_returns_supplier_id", table_name="supplier_returns")
        op.drop_index("ix_supplier_returns_branch_id", table_name="supplier_returns")
        op.drop_index("ix_supplier_returns_tenant_id", table_name="supplier_returns")
        op.drop_table("supplier_returns")
