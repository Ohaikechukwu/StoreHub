"""Add standard patient registration fields."""
from alembic import op
import sqlalchemy as sa

revision = "0073_patient_registration_fields"
down_revision = "0072_portal_threads"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.add_column("patients", sa.Column("national_id", sa.String(length=80), nullable=True))
    op.add_column("patients", sa.Column("referral_source", sa.String(length=40), nullable=True))
    op.add_column("patients", sa.Column("blood_group", sa.String(length=10), nullable=True))
    op.add_column("patients", sa.Column("marital_status", sa.String(length=30), nullable=True))

def downgrade() -> None:
    op.drop_column("patients", "marital_status")
    op.drop_column("patients", "blood_group")
    op.drop_column("patients", "referral_source")
    op.drop_column("patients", "national_id")
