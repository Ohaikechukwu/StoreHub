"""Add the cloud persistence boundary for store-local installations."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0045_store_node_replication"
down_revision = "0044_budgets"
branch_labels = None
depends_on = None

NEW_TABLES = (
    # StoreNode now references StoreNodeRelease in the current metadata.  This
    # must therefore exist even when replaying this historic migration against
    # a database that predates staged-release control.
    "store_node_releases",
    "store_nodes",
    "edge_replication_inbox",
    "edge_replication_outbox",
    "edge_replication_checkpoints",
    "store_node_backups",
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for name in NEW_TABLES:
        if not inspector.has_table(name):
            Base.metadata.tables[name].create(bind)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for name in reversed(NEW_TABLES):
        if inspector.has_table(name):
            Base.metadata.tables[name].drop(bind)
