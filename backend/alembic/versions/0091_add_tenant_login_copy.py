"""Add tenant-controlled copy for workspace sign-in pages."""

import sqlalchemy as sa

from alembic import op


revision = "0091_add_tenant_login_copy"
down_revision = "0090_add_tenant_public_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("tenant_settings") as batch:
        batch.add_column(sa.Column("login_eyebrow", sa.String(length=120), nullable=True))
        batch.add_column(sa.Column("login_headline", sa.String(length=240), nullable=True))
        batch.add_column(sa.Column("login_description", sa.String(length=500), nullable=True))
        batch.add_column(sa.Column("login_footer", sa.String(length=160), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tenant_settings") as batch:
        batch.drop_column("login_footer")
        batch.drop_column("login_description")
        batch.drop_column("login_headline")
        batch.drop_column("login_eyebrow")
