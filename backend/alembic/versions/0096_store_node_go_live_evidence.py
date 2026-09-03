"""Record the evidence required before an offline node can be approved."""

import sqlalchemy as sa

from alembic import op


revision = "0096_store_node_go_live_evidence"
down_revision = "0095_tenant_operating_mode"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("store_nodes") as batch:
        batch.add_column(sa.Column("bootstrap_completed_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("backup_restore_verified_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("backup_restore_verified_by_user_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("offline_approved_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("offline_approved_by_user_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key("fk_store_nodes_backup_restore_verified_by_user", "users", ["backup_restore_verified_by_user_id"], ["id"])
        batch.create_foreign_key("fk_store_nodes_offline_approved_by_user", "users", ["offline_approved_by_user_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("store_nodes") as batch:
        batch.drop_constraint("fk_store_nodes_offline_approved_by_user", type_="foreignkey")
        batch.drop_constraint("fk_store_nodes_backup_restore_verified_by_user", type_="foreignkey")
        batch.drop_column("offline_approved_by_user_id")
        batch.drop_column("offline_approved_at")
        batch.drop_column("backup_restore_verified_by_user_id")
        batch.drop_column("backup_restore_verified_at")
        batch.drop_column("bootstrap_completed_at")
