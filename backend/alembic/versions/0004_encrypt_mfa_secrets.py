"""Expand storage for encrypted MFA secrets."""

from alembic import op
import sqlalchemy as sa

revision = "0004_encrypt_mfa_secrets"
down_revision = "0003_auth_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("users") as batch:
            batch.alter_column("mfa_secret", existing_type=sa.String(length=64),
                               type_=sa.String(length=255), existing_nullable=True)
    else:
        op.alter_column("users", "mfa_secret", existing_type=sa.String(length=64),
                        type_=sa.String(length=255), existing_nullable=True)


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("users") as batch:
            batch.alter_column("mfa_secret", existing_type=sa.String(length=255),
                               type_=sa.String(length=64), existing_nullable=True)
    else:
        op.alter_column("users", "mfa_secret", existing_type=sa.String(length=255),
                        type_=sa.String(length=64), existing_nullable=True)
