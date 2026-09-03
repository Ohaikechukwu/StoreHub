"""Add the durable outbox used inside a store-local database."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0046_local_transactional_outbox"
down_revision = "0045_store_node_replication"
branch_labels = None
depends_on = None

NEW_TABLES = ("local_replication_state", "local_replication_outbox")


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
