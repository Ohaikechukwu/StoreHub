"""Add patient portal consent, read receipts, and tenant wallet ledger."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base


revision = "0084_patient_portal_wallet_and_consent"
down_revision = "0083_loyalty_transaction_return_uniqueness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    op.add_column("patients", sa.Column("email_notifications_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("patients", sa.Column("sms_notifications_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("patients", sa.Column("portal_privacy_consent_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("patient_communications", sa.Column("sender_type", sa.String(length=20), nullable=False, server_default="staff"))
    op.add_column("patient_communications", sa.Column("read_at", sa.DateTime(timezone=True), nullable=True))
    for name in ("patient_wallets", "patient_wallet_transactions"):
        if not sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].create(connection)


def downgrade() -> None:
    connection = op.get_bind()
    for name in ("patient_wallet_transactions", "patient_wallets"):
        if sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].drop(connection)
    op.drop_column("patient_communications", "read_at")
    op.drop_column("patient_communications", "sender_type")
    op.drop_column("patients", "portal_privacy_consent_at")
    op.drop_column("patients", "sms_notifications_enabled")
    op.drop_column("patients", "email_notifications_enabled")
