"""Store only digests of opaque refresh-session secrets."""

import sqlalchemy as sa

from alembic import op


revision = "0102_opaque_refresh_session_secrets"
down_revision = "0101_trusted_platform_role_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auth_sessions", sa.Column("refresh_token_hash", sa.String(length=128), nullable=True))
    op.create_index("ix_auth_sessions_refresh_token_hash", "auth_sessions", ["refresh_token_hash"], unique=True)
    # A legacy signed refresh JWT cannot be converted to a one-way digest
    # because the server never stored its raw value. Revoke the whole legacy
    # session set so its still-valid access tokens are rejected immediately.
    op.execute(sa.text("UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP WHERE revoked_at IS NULL"))


def downgrade() -> None:
    op.drop_index("ix_auth_sessions_refresh_token_hash", table_name="auth_sessions")
    op.drop_column("auth_sessions", "refresh_token_hash")
