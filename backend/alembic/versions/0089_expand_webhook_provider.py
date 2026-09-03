"""Allow webhook receipts to retain tenant payment-method identifiers."""
from alembic import op
import sqlalchemy as sa

revision = "0089_expand_webhook_provider"
down_revision = "0088_wallet_paystack_attempts"
branch_labels = None
depends_on = None

def upgrade() -> None:
    # See 0087: batch mode makes the type change portable to SQLite.
    with op.batch_alter_table("payment_webhook_receipts") as batch:
        batch.alter_column(
            "provider",
            existing_type=sa.String(length=30),
            type_=sa.String(length=120),
            existing_nullable=False,
        )

def downgrade() -> None:
    with op.batch_alter_table("payment_webhook_receipts") as batch:
        batch.alter_column(
            "provider",
            existing_type=sa.String(length=120),
            type_=sa.String(length=30),
            existing_nullable=False,
        )
