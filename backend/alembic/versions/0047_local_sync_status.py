"""Persist the store node's most recent cloud synchronization state."""

from alembic import op
import sqlalchemy as sa

revision = "0047_local_sync_status"
down_revision = "0046_local_transactional_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("local_replication_state")}
    if "last_cloud_success_at" not in columns:
        op.add_column("local_replication_state", sa.Column("last_cloud_success_at", sa.DateTime(timezone=True)))
    if "last_cloud_error" not in columns:
        op.add_column("local_replication_state", sa.Column("last_cloud_error", sa.Text()))


def downgrade() -> None:
    op.drop_column("local_replication_state", "last_cloud_error")
    op.drop_column("local_replication_state", "last_cloud_success_at")
