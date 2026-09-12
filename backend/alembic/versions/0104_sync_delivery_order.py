"""Serialize sync publication in transaction commit order per tenant."""

import sqlalchemy as sa
from alembic import op

revision = "0104_sync_delivery_order"
down_revision = "0103_security_email_deliveries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sync_outbox_positions",
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("last_sequence", sa.BigInteger(), nullable=False),
    )
    op.add_column("sync_outbox", sa.Column("delivery_sequence", sa.BigInteger(), nullable=True))
    # Migration DDL holds a write lock until commit. Historical entries retain
    # their old relative order; old cursors replay retained history once.
    op.execute(sa.text("""
        WITH positions AS (
            SELECT id, ROW_NUMBER() OVER (PARTITION BY tenant_id ORDER BY created_at, id) AS seq
            FROM sync_outbox
        )
        UPDATE sync_outbox SET delivery_sequence = (
            SELECT seq FROM positions WHERE positions.id = sync_outbox.id
        )
    """))
    op.execute(sa.text("""
        INSERT INTO sync_outbox_positions (tenant_id, last_sequence)
        SELECT tenant_id, MAX(delivery_sequence) FROM sync_outbox GROUP BY tenant_id
    """))
    with op.batch_alter_table("sync_outbox") as batch:
        batch.alter_column("delivery_sequence", existing_type=sa.BigInteger(), nullable=False)
        batch.create_unique_constraint("uq_sync_outbox_delivery", ["tenant_id", "delivery_sequence"])


def downgrade() -> None:
    with op.batch_alter_table("sync_outbox") as batch:
        batch.drop_constraint("uq_sync_outbox_delivery", type_="unique")
        batch.drop_column("delivery_sequence")
    op.drop_table("sync_outbox_positions")
