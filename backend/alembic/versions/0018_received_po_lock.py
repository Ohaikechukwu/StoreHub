"""Record when a fully received purchase order becomes immutable."""

import sqlalchemy as sa
from alembic import op

revision = "0018_received_po_lock"
down_revision = "0017_po_line_receipt_details"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("purchase_orders") as batch:
        batch.add_column(sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("purchase_orders") as batch:
        batch.drop_column("locked_at")
