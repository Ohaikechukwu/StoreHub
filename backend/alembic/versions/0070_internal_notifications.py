"""Add user-scoped internal notifications."""
from alembic import op
import sqlalchemy as sa
from app import models as _models
from app.models.base import Base
revision = "0070_internal_notifications"
down_revision = "0069_communication_delivery_tracking"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("internal_notifications"):
        Base.metadata.tables["internal_notifications"].create(bind)
def downgrade() -> None:
    op.drop_table("internal_notifications")
