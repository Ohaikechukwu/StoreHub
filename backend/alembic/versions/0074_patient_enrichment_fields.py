"""Add progressive patient profile fields."""
from alembic import op
import sqlalchemy as sa
revision = "0074_patient_enrichment_fields"
down_revision = "0073_patient_registration_fields"
branch_labels = None
depends_on = None
def upgrade() -> None:
    for name, length in (("emergency_contact_name",160),("emergency_contact_relationship",80),("emergency_contact_phone",40),("payment_type",30),("occupation",120),("religion",80),("preferred_language",80),("photo_url",600)):
        op.add_column("patients", sa.Column(name, sa.String(length=length), nullable=True))
def downgrade() -> None:
    for name, _ in (("photo_url",600),("preferred_language",80),("religion",80),("occupation",120),("payment_type",30),("emergency_contact_phone",40),("emergency_contact_relationship",80),("emergency_contact_name",160)):
        op.drop_column("patients", name)
