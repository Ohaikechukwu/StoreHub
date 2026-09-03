"""Add customer CRM activity and tenant loyalty records."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base


revision = "0082_customer_crm_loyalty"
down_revision = "0081_merge_manual_payment_and_hmo_claim_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    for name in ("customer_notes", "customer_follow_ups", "loyalty_programs",
                 "customer_loyalty_accounts", "loyalty_transactions"):
        if not sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].create(connection)


def downgrade() -> None:
    connection = op.get_bind()
    for name in ("loyalty_transactions", "customer_loyalty_accounts", "loyalty_programs",
                 "customer_follow_ups", "customer_notes"):
        if sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].drop(connection)
