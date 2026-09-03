"""Add staged store-node release control and per-node assignment state."""

import sqlalchemy as sa

from alembic import op
from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0049_store_node_release_control"
down_revision = "0048_local_backup_status"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("store_node_releases"):
        Base.metadata.tables["store_node_releases"].create(bind)
    columns = {item["name"] for item in inspector.get_columns("store_nodes")}
    if "target_release_id" not in columns:
        op.add_column("store_nodes", sa.Column("target_release_id", sa.Uuid(), nullable=True))
        op.create_foreign_key("fk_store_nodes_target_release", "store_nodes", "store_node_releases",
                              ["target_release_id"], ["id"])
        op.create_index("ix_store_nodes_target_release_id", "store_nodes", ["target_release_id"])
    if "update_status" not in columns:
        op.add_column("store_nodes", sa.Column("update_status", sa.String(length=30),
                                                 nullable=False, server_default="unassigned"))
    if "update_status_at" not in columns:
        op.add_column("store_nodes", sa.Column("update_status_at", sa.DateTime(timezone=True)))
    if "update_error" not in columns:
        op.add_column("store_nodes", sa.Column("update_error", sa.Text()))


def downgrade() -> None:
    op.drop_column("store_nodes", "update_error")
    op.drop_column("store_nodes", "update_status_at")
    op.drop_column("store_nodes", "update_status")
    op.drop_index("ix_store_nodes_target_release_id", table_name="store_nodes")
    op.drop_constraint("fk_store_nodes_target_release", "store_nodes", type_="foreignkey")
    op.drop_column("store_nodes", "target_release_id")
    op.drop_table("store_node_releases")
