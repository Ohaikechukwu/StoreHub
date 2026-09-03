"""Track store-node backup upload state in the local replication record."""

import sqlalchemy as sa

from alembic import op

revision = "0048_local_backup_status"
down_revision = "0047_local_sync_status"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("local_replication_state")}
    if "last_backup_at" not in columns:
        op.add_column("local_replication_state", sa.Column("last_backup_at", sa.DateTime(timezone=True)))
    if "last_backup_sequence" not in columns:
        op.add_column("local_replication_state", sa.Column(
            "last_backup_sequence", sa.Integer(), nullable=False, server_default="0"))
    if "last_backup_error" not in columns:
        op.add_column("local_replication_state", sa.Column("last_backup_error", sa.Text()))


def downgrade() -> None:
    op.drop_column("local_replication_state", "last_backup_error")
    op.drop_column("local_replication_state", "last_backup_sequence")
    op.drop_column("local_replication_state", "last_backup_at")
