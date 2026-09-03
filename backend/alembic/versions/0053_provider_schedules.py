"""Add clinician working hours and leave schedules."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0053_provider_schedules"
down_revision = "0052_clinical_observations"
branch_labels = None
depends_on = None

def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("provider_schedules"):
        Base.metadata.tables["provider_schedules"].create(bind)

def downgrade() -> None:
    op.drop_table("provider_schedules")
