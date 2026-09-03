"""Add patient next-of-kin and emergency contacts."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0054_patient_contacts"
down_revision = "0053_provider_schedules"
branch_labels = None
depends_on = None

def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("patient_contacts"):
        Base.metadata.tables["patient_contacts"].create(bind)

def downgrade() -> None:
    op.drop_table("patient_contacts")
