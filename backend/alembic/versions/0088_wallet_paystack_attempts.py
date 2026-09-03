"""Support tenant Paystack wallet funding attempts."""
from alembic import op
import sqlalchemy as sa

revision = "0088_wallet_paystack_attempts"
down_revision = "0087_expand_clinical_payment_provider"
branch_labels = None
depends_on = None

def upgrade() -> None:
    # SQLite requires a table rebuild for nullability changes.
    with op.batch_alter_table("clinical_payment_attempts") as batch:
        batch.alter_column("service_authorization_id", nullable=True)
        batch.add_column(sa.Column("wallet_id", sa.Uuid(), nullable=True))
        batch.add_column(
            sa.Column(
                "purpose",
                sa.String(length=30),
                nullable=False,
                server_default="clinical_invoice",
            )
        )

def downgrade() -> None:
    with op.batch_alter_table("clinical_payment_attempts") as batch:
        batch.drop_column("purpose")
        batch.drop_column("wallet_id")
        batch.alter_column("service_authorization_id", nullable=False)
