"""Allow payment attempts to retain the complete payment-method identifier."""

from alembic import op
import sqlalchemy as sa


revision = "0087_expand_clinical_payment_provider"
down_revision = "0086_patient_portal_virtual_and_wellness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite does not support ALTER COLUMN TYPE; batch mode recreates the
    # table there and emits a direct ALTER on databases that support it.
    with op.batch_alter_table("clinical_payment_attempts") as batch:
        batch.alter_column(
            "provider",
            existing_type=sa.String(length=30),
            type_=sa.String(length=120),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("clinical_payment_attempts") as batch:
        batch.alter_column(
            "provider",
            existing_type=sa.String(length=120),
            type_=sa.String(length=30),
            existing_nullable=False,
        )
