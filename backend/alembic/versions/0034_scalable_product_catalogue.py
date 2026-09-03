"""Scale product catalogue lookup and gate POS on PO receipt."""

import sqlalchemy as sa
from alembic import op


revision = "0034_scalable_product_catalogue"
down_revision = "0033_license_amount_bigint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("products", sa.Column("pos_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    # SQLite does not support ALTER COLUMN. Its retained false default matches
    # the required behaviour for newly imported catalogue references.
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column("products", "pos_enabled", server_default=None)
    # Preserve availability for historical products that already have stock or
    # sales, while newly imported catalogue references start POS-disabled.
    op.execute("""
        UPDATE products AS product SET pos_enabled = TRUE
        WHERE EXISTS (SELECT 1 FROM stock_balances AS balance WHERE balance.product_id = product.id)
           OR EXISTS (SELECT 1 FROM sale_lines AS line WHERE line.product_id = product.id)
           OR EXISTS (
               SELECT 1 FROM purchase_order_lines AS line
               JOIN purchase_orders AS purchase_order ON purchase_order.id = line.purchase_order_id
               WHERE line.product_id = product.id AND line.received_quantity > 0
           )
    """)
    op.create_index("ix_products_tenant_name", "products", ["tenant_id", "name"])
    op.create_index("ix_products_tenant_pos_enabled", "products", ["tenant_id", "pos_enabled"])
    # PostgreSQL full-text search supports strict multi-word prefix lookup and
    # avoids a table scan for every PO/POS keystroke at large catalogue sizes.
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            CREATE INDEX ix_products_catalog_search ON products USING GIN (
                to_tsvector('simple', coalesce(name, '') || ' ' || coalesce(sku, '') || ' ' || coalesce(barcode, ''))
            )
        """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_products_catalog_search")
    op.drop_index("ix_products_tenant_pos_enabled", table_name="products")
    op.drop_index("ix_products_tenant_name", table_name="products")
    op.drop_column("products", "pos_enabled")
