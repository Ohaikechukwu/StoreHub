"""Allow loyalty adjustments for more than one partial return of a sale."""

from alembic import op

from app import models as _models  # noqa: F401
from app.models.base import Base


revision = "0083_loyalty_transaction_return_uniqueness"
down_revision = "0082_customer_crm_loyalty"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Recreate from the current ORM definition so SQLite loses the former
    # unnamed UNIQUE(sale_id, transaction_type) constraint as well.
    with op.batch_alter_table(
        "loyalty_transactions",
        recreate="always",
        copy_from=Base.metadata.tables["loyalty_transactions"],
    ):
        pass


def downgrade() -> None:
    # The old constraint incorrectly rejected legitimate partial returns.
    # Retaining the more permissive table is the safe downgrade behaviour.
    pass
