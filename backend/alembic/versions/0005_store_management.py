"""Add customers, taxes, expenses, and sale customer attribution."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0005_store_management"
down_revision = "0004_encrypt_mfa_secrets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    for name in ("customers", "tax_rates", "expenses"):
        if not sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].create(connection)
    columns = {item["name"] for item in sa.inspect(connection).get_columns("sales")}
    if "customer_id" not in columns:
        op.add_column("sales", sa.Column("customer_id", sa.Uuid(), nullable=True))
        op.create_index("ix_sales_customer_id", "sales", ["customer_id"])
        if connection.dialect.name != "sqlite":
            op.create_foreign_key("fk_sales_customer_id", "sales", "customers", ["customer_id"], ["id"])


def downgrade() -> None:
    connection = op.get_bind()
    if "customer_id" in {item["name"] for item in sa.inspect(connection).get_columns("sales")}:
        if connection.dialect.name != "sqlite":
            op.drop_constraint("fk_sales_customer_id", "sales", type_="foreignkey")
        op.drop_index("ix_sales_customer_id", table_name="sales")
        op.drop_column("sales", "customer_id")
    for name in ("expenses", "tax_rates", "customers"):
        if sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].drop(connection)
