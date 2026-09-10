"""Queue encrypted account-recovery email delivery."""

import sqlalchemy as sa

from alembic import op


revision = "0103_security_email_deliveries"
down_revision = "0102_opaque_refresh_session_secrets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "security_email_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("purpose", sa.String(length=40), nullable=False),
        sa.Column("payload_ciphertext", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="queued"),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_message_id", sa.String(length=200), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
    )
    op.create_index("ix_security_email_deliveries_user_id", "security_email_deliveries", ["user_id"])
    op.create_index("ix_security_email_deliveries_purpose", "security_email_deliveries", ["purpose"])
    op.create_index("ix_security_email_deliveries_status", "security_email_deliveries", ["status"])
    op.create_index("ix_security_email_deliveries_next_attempt_at", "security_email_deliveries", ["next_attempt_at"])


def downgrade() -> None:
    op.drop_table("security_email_deliveries")
