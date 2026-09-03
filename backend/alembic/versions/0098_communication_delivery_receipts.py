"""Retain provider delivery receipt state separately from send acceptance."""

import sqlalchemy as sa

from alembic import op


revision = "0098_communication_delivery_receipts"
down_revision = "0097_communication_delivery_retries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("patient_communications") as batch:
        batch.add_column(sa.Column("delivery_status", sa.String(length=30), nullable=True))
        batch.add_column(sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("provider_event_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("patient_communications") as batch:
        batch.drop_column("provider_event_at")
        batch.drop_column("delivered_at")
        batch.drop_column("delivery_status")
