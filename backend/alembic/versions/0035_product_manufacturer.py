"""Store product manufacturers separately from their display names."""

import sqlalchemy as sa
from alembic import op


revision = "0035_product_manufacturer"
down_revision = "0034_scalable_product_catalogue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("products", sa.Column("manufacturer", sa.String(length=160), nullable=True))
    op.create_index("ix_products_tenant_manufacturer", "products", ["tenant_id", "manufacturer"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP INDEX IF EXISTS ix_products_catalog_search")
        op.execute("""
            CREATE INDEX ix_products_catalog_search ON products USING GIN (
                to_tsvector('simple', coalesce(name, '') || ' ' || coalesce(manufacturer, '') || ' '
                    || coalesce(sku, '') || ' ' || coalesce(barcode, ''))
            )
        """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP INDEX IF EXISTS ix_products_catalog_search")
        op.execute("""
            CREATE INDEX ix_products_catalog_search ON products USING GIN (
                to_tsvector('simple', coalesce(name, '') || ' ' || coalesce(sku, '') || ' '
                    || coalesce(barcode, ''))
            )
        """)
    op.drop_index("ix_products_tenant_manufacturer", table_name="products")
    op.drop_column("products", "manufacturer")
