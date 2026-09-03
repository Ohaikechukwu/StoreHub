"""Add virtual care, portal submissions, and patient wellness goals."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0086_patient_portal_virtual_and_wellness"
down_revision = "0085_patient_portal_family_refills_arrivals"
branch_labels = None
depends_on = None
def upgrade() -> None:
    connection = op.get_bind()
    for name in ("patient_telemedicine_visits", "patient_portal_submissions", "patient_wellness_goals"):
        if not sa.inspect(connection).has_table(name): Base.metadata.tables[name].create(connection)
def downgrade() -> None:
    connection = op.get_bind()
    for name in ("patient_wellness_goals", "patient_portal_submissions", "patient_telemedicine_visits"):
        if sa.inspect(connection).has_table(name): Base.metadata.tables[name].drop(connection)
