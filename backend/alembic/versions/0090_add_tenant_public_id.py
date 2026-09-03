"""Add an opaque public identifier for browser tenant routing."""

import uuid

import sqlalchemy as sa

from alembic import op

revision = "0090_add_tenant_public_id"
down_revision = "0089_expand_webhook_provider"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("public_id", sa.Uuid(), nullable=True))
    bind = op.get_bind()
    tenants = sa.table("tenants", sa.column("id", sa.Uuid()), sa.column("public_id", sa.Uuid()))
    for row in bind.execute(sa.select(tenants.c.id)).mappings():
        bind.execute(
            tenants.update().where(tenants.c.id == row["id"]).values(public_id=uuid.uuid4())
        )
    # SQLite needs table recreation for a NOT NULL/UNIQUE change, while
    # PostgreSQL applies the same batch directly.
    with op.batch_alter_table("tenants") as batch:
        batch.alter_column("public_id", nullable=False)
        batch.create_unique_constraint("uq_tenants_public_id", ["public_id"])


def downgrade() -> None:
    with op.batch_alter_table("tenants") as batch:
        batch.drop_constraint("uq_tenants_public_id", type_="unique")
        batch.drop_column("public_id")
