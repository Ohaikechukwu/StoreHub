"""Add approval and remittance evidence to tenant insurance claims."""

from alembic import op
import sqlalchemy as sa


revision = "0080_hmo_claim_remittance"
down_revision = "0079_consultation_and_hmo_service_coverage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("insurance_claims", sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("insurance_claims", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("insurance_claims", sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("insurance_claims", sa.Column("approved_amount", sa.Numeric(14, 2), nullable=True))
    op.add_column("insurance_claims", sa.Column("settled_amount", sa.Numeric(14, 2), nullable=True))
    op.add_column("insurance_claims", sa.Column("remittance_reference", sa.String(length=160), nullable=True))


def downgrade() -> None:
    op.drop_column("insurance_claims", "remittance_reference")
    op.drop_column("insurance_claims", "settled_amount")
    op.drop_column("insurance_claims", "approved_amount")
    op.drop_column("insurance_claims", "paid_at")
    op.drop_column("insurance_claims", "approved_at")
    op.drop_column("insurance_claims", "submitted_at")
