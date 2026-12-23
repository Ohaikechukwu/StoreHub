"""Customer credit limits: cap the outstanding POS credit per customer."""
import sqlalchemy as sa

from alembic import op

revision = "0111_customer_credit_limits"
down_revision = "0110_promotions"
branch_labels = None
depends_on = None


def _has_column(inspector, table: str, column: str) -> bool:
    return column in {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not _has_column(inspector, "customers", "credit_limit"):
        op.add_column("customers", sa.Column("credit_limit", sa.Numeric(14, 2), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_column(inspector, "customers", "credit_limit"):
        op.drop_column("customers", "credit_limit")
