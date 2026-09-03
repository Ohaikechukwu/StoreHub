"""Add structured hospital observations, consultation notes and referrals."""

from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0052_clinical_observations"
down_revision = "0051_appointments_and_lab_reviews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for name in ("vital_signs", "patient_allergies", "consultation_notes", "referrals"):
        if not inspector.has_table(name):
            Base.metadata.tables[name].create(bind)


def downgrade() -> None:
    for name in ("referrals", "consultation_notes", "patient_allergies", "vital_signs"):
        op.drop_table(name)
