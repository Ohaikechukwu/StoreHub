"""Add emergency triage and disposition records."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0057_emergency_visits"
down_revision = "0056_patient_problems"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("emergency_visits"):
        Base.metadata.tables["emergency_visits"].create(bind)
def downgrade() -> None:
    op.drop_table("emergency_visits")
