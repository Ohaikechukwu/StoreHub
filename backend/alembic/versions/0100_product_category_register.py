"""Tenant-managed product category register, backfilled from existing products."""

import sqlalchemy as sa
from sqlalchemy import text

from alembic import op


revision = "0100_product_category_register"
down_revision = "0099_hot_path_composite_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "product_categories",
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("description", sa.String(length=240), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name"),
    )
    op.create_index("ix_product_categories_tenant_id", "product_categories", ["tenant_id"])
    op.create_index("ix_product_categories_tenant_active", "product_categories",
                    ["tenant_id", "active"])

    # Backfill: every distinct category already in use becomes a register row,
    # so existing products keep resolving against the vocabulary they created.
    op.execute("""
        INSERT INTO product_categories (created_at, updated_at, id, tenant_id, name, active)
        SELECT NOW(), NOW(), gen_random_uuid(), p.tenant_id,
               initcap(trim(p.category)), true
        FROM products p
        WHERE p.category IS NOT NULL AND trim(p.category) <> ''
        GROUP BY p.tenant_id, initcap(trim(p.category))
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    op.drop_index("ix_product_categories_tenant_active", table_name="product_categories")
    op.drop_index("ix_product_categories_tenant_id", table_name="product_categories")
    op.drop_table("product_categories")
