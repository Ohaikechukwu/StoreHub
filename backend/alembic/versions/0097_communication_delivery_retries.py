"""Persist communication delivery scheduling and provider references."""

import sqlalchemy as sa

from alembic import op


revision = "0097_communication_delivery_retries"
down_revision = "0096_store_node_go_live_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("patient_communications") as batch:
        batch.add_column(sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("provider_message_id", sa.String(length=200), nullable=True))
        batch.create_index("ix_patient_communications_next_attempt_at", ["next_attempt_at"])


def downgrade() -> None:
    with op.batch_alter_table("patient_communications") as batch:
        batch.drop_index("ix_patient_communications_next_attempt_at")
        batch.drop_column("provider_message_id")
        batch.drop_column("last_attempt_at")
        batch.drop_column("next_attempt_at")
