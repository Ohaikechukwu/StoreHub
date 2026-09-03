"""Add caregiver access, refill requests, and patient arrival queue."""

from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0085_patient_portal_family_refills_arrivals"
down_revision = "0084_patient_portal_wallet_and_consent"
branch_labels = None
depends_on = None

def upgrade() -> None:
    connection = op.get_bind()
    for name in ("patient_portal_dependent_access", "patient_refill_requests", "patient_arrivals"):
        if not sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].create(connection)

def downgrade() -> None:
    connection = op.get_bind()
    for name in ("patient_arrivals", "patient_refill_requests", "patient_portal_dependent_access"):
        if sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].drop(connection)
