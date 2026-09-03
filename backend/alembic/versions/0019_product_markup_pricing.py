"""Store transparent product markup settings alongside the selling price."""

import sqlalchemy as sa
from alembic import op

revision = "0019_product_markup_pricing"
down_revision = "0018_received_po_lock"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.add_column(sa.Column("pricing_method", sa.String(length=20), nullable=False, server_default="manual"))
        batch.add_column(sa.Column("markup_value", sa.Numeric(precision=10, scale=4), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.drop_column("markup_value")
        batch.drop_column("pricing_method")
