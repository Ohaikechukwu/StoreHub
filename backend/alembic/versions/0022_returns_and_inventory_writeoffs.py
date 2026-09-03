"""Make refunds and expired-goods write-offs fully traceable."""

import sqlalchemy as sa
from alembic import op

# Alembic's default version table stores identifiers in VARCHAR(32).  Keep the
# revision safely below that limit so PostgreSQL can record the upgrade.
revision = "0022_return_writeoffs"
down_revision = "0021_sale_seller"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("sale_returns") as batch:
        batch.add_column(sa.Column("cash_session_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("refunded_by_user_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("refund_method", sa.String(length=30), nullable=False, server_default="cash"))
        batch.add_column(sa.Column("item_condition", sa.String(length=30), nullable=False, server_default="resellable"))
        batch.create_foreign_key("fk_sale_returns_cash_session", "cash_sessions", ["cash_session_id"], ["id"])
        batch.create_foreign_key("fk_sale_returns_refunded_by_user", "users", ["refunded_by_user_id"], ["id"])
        batch.create_index("ix_sale_returns_cash_session_id", ["cash_session_id"])
        batch.create_index("ix_sale_returns_refunded_by_user_id", ["refunded_by_user_id"])
    op.create_table(
        "inventory_write_offs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("branch_id", sa.Uuid(), sa.ForeignKey("branches.id"), nullable=False),
        sa.Column("product_id", sa.Uuid(), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("batch_number", sa.String(length=80), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("unit_cost", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("reason", sa.String(length=240), nullable=False),
        sa.Column("condition", sa.String(length=30), nullable=False, server_default="expired"),
        sa.Column("written_off_by_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
    )
    op.create_index("ix_inventory_write_offs_tenant_id", "inventory_write_offs", ["tenant_id"])
    op.create_index("ix_inventory_write_offs_branch_id", "inventory_write_offs", ["branch_id"])
    op.create_index("ix_inventory_write_offs_product_id", "inventory_write_offs", ["product_id"])
    op.create_index("ix_inventory_write_offs_written_off_by_user_id", "inventory_write_offs", ["written_off_by_user_id"])


def downgrade() -> None:
    op.drop_table("inventory_write_offs")
    with op.batch_alter_table("sale_returns") as batch:
        batch.drop_index("ix_sale_returns_refunded_by_user_id")
        batch.drop_index("ix_sale_returns_cash_session_id")
        batch.drop_constraint("fk_sale_returns_refunded_by_user", type_="foreignkey")
        batch.drop_constraint("fk_sale_returns_cash_session", type_="foreignkey")
        batch.drop_column("item_condition")
        batch.drop_column("refund_method")
        batch.drop_column("refunded_by_user_id")
        batch.drop_column("cash_session_id")
