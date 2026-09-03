"""Require independent verification for manually submitted clinical payments."""

from alembic import op
import sqlalchemy as sa


revision = "0080_manual_clinical_payment_verification"
down_revision = "0079_consultation_and_hmo_service_coverage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    is_sqlite = op.get_bind().dialect.name == "sqlite"
    op.add_column("clinical_payment_attempts", sa.Column("submitted_by", sa.Uuid(), nullable=True) if is_sqlite else sa.Column("submitted_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True))
    op.add_column("clinical_payment_attempts", sa.Column("submitted_reference", sa.String(length=160), nullable=True))
    op.add_column("clinical_payment_attempts", sa.Column("proof_url", sa.String(length=500), nullable=True))
    op.add_column("clinical_payment_attempts", sa.Column("verified_by", sa.Uuid(), nullable=True) if is_sqlite else sa.Column("verified_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True))
    op.add_column("clinical_payment_attempts", sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("clinical_payment_attempts", sa.Column("verification_note", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("clinical_payment_attempts", "verification_note")
    op.drop_column("clinical_payment_attempts", "verified_at")
    op.drop_column("clinical_payment_attempts", "verified_by")
    op.drop_column("clinical_payment_attempts", "proof_url")
    op.drop_column("clinical_payment_attempts", "submitted_reference")
    op.drop_column("clinical_payment_attempts", "submitted_by")
