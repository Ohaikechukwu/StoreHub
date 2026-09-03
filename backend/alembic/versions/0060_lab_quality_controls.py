"""Add laboratory quality-control runs."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0060_lab_quality_controls"
down_revision = "0059_lab_specimens"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("lab_quality_controls"):
        Base.metadata.tables["lab_quality_controls"].create(bind)
def downgrade() -> None:
    op.drop_table("lab_quality_controls")
