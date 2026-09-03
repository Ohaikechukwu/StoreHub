"""Add richer product-master fields and immutable price history."""

import sqlalchemy as sa
from alembic import op


revision = "0037_product_master_and_price_history"
down_revision = "0036_inventory_batch_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.add_column(sa.Column("generic_name", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("strength", sa.String(length=80), nullable=True))
        batch.add_column(sa.Column("dosage_form", sa.String(length=80), nullable=True))
        batch.add_column(sa.Column("pack_description", sa.String(length=120), nullable=True))
        batch.add_column(sa.Column("purchase_unit", sa.String(length=20), nullable=True))
        batch.add_column(sa.Column("purchase_unit_quantity", sa.Numeric(14, 3), nullable=True))
        batch.add_column(sa.Column("reorder_max", sa.Integer(), nullable=True))
    op.create_table(
        "product_price_history",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("product_id", sa.UUID(), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("selling_price", sa.Numeric(14, 2), nullable=False),
        sa.Column("cost_price", sa.Numeric(14, 2), nullable=False),
        sa.Column("reason", sa.String(length=240), nullable=True),
        sa.Column("source_type", sa.String(length=40), nullable=False, server_default="catalogue"),
        sa.Column("changed_by_user_id", sa.UUID(), sa.ForeignKey("users.id"), nullable=True),
    )
    op.create_index("ix_product_price_history_tenant_id", "product_price_history", ["tenant_id"])
    op.create_index("ix_product_price_history_product_id", "product_price_history", ["product_id"])


def downgrade() -> None:
    op.drop_index("ix_product_price_history_product_id", table_name="product_price_history")
    op.drop_index("ix_product_price_history_tenant_id", table_name="product_price_history")
    op.drop_table("product_price_history")
    with op.batch_alter_table("products") as batch:
        batch.drop_column("reorder_max")
        batch.drop_column("purchase_unit_quantity")
        batch.drop_column("purchase_unit")
        batch.drop_column("pack_description")
        batch.drop_column("dosage_form")
        batch.drop_column("strength")
        batch.drop_column("generic_name")
