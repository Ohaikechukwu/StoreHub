"""Add operational service-area ownership to products."""
from alembic import op
import sqlalchemy as sa

revision = "0042_product_service_area"
down_revision = "0041_ledger_subledger_extensions"
branch_labels = None
depends_on = None

def upgrade():
    with op.batch_alter_table("products") as batch:
        batch.add_column(sa.Column("service_area", sa.String(length=24), nullable=False, server_default="store"))
    # The importer already records pharmacy-like categories. Use only this
    # high-confidence signal; all other products remain store for review.
    op.execute(sa.text("""
        UPDATE products
        SET service_area = 'pharmacy'
        WHERE lower(coalesce(category, '')) IN ('pharmacy', 'drug', 'drugs', 'medicine', 'medicines')
    """))
    op.create_index("ix_products_service_area", "products", ["service_area"])

def downgrade():
    op.drop_index("ix_products_service_area", table_name="products")
    with op.batch_alter_table("products") as batch:
        batch.drop_column("service_area")
