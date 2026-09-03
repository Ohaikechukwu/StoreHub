"""Add eligibility and preauthorization tracking to insurance claims."""
from alembic import op
import sqlalchemy as sa
revision = "0065_insurance_eligibility"
down_revision = "0064_patient_communications"
branch_labels = None
depends_on = None
def upgrade() -> None:
    op.add_column("insurance_claims", sa.Column("eligibility_status", sa.String(length=20), server_default="pending", nullable=False))
    op.add_column("insurance_claims", sa.Column("preauthorization_status", sa.String(length=20), server_default="not_required", nullable=False))
    op.add_column("insurance_claims", sa.Column("authorization_number", sa.String(length=120), nullable=True))
def downgrade() -> None:
    for name in ("authorization_number", "preauthorization_status", "eligibility_status"):
        op.drop_column("insurance_claims", name)
