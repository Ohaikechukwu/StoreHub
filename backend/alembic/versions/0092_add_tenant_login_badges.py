"""Add tenant-controlled sign-in page badges."""

import sqlalchemy as sa

from alembic import op


revision = "0092_add_tenant_login_badges"
down_revision = "0091_add_tenant_login_copy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("tenant_settings") as batch:
        batch.add_column(sa.Column("login_badges", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tenant_settings") as batch:
        batch.drop_column("login_badges")
