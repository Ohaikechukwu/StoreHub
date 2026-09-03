"""Link billable diagnostic orders to their accounting documents."""

import sqlalchemy as sa

from alembic import op


revision = "0050_diagnostic_order_billing"
down_revision = "0049_store_node_release_control"
branch_labels = None
depends_on = None


def _columns(inspector, table: str) -> set[str]:
    return {column["name"] for column in inspector.get_columns(table)}


def _add_billing_columns(table: str) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = _columns(inspector, table)
    if "charge_amount" not in columns:
        op.add_column(table, sa.Column("charge_amount", sa.Numeric(14, 2), nullable=False,
                                       server_default="0"))
    if "invoice_id" not in columns:
        op.add_column(table, sa.Column("invoice_id", sa.Uuid(), nullable=True))
    # SQLite cannot add a foreign-key constraint after creating a table.  The
    # runtime and fresh schema still enforce this relation; for an upgrade of a
    # local SQLite database retain the column/index without an unsupported ALTER.
    if bind.dialect.name != "sqlite" and "invoice_id" in _columns(sa.inspect(bind), table):
        op.create_foreign_key(f"fk_{table}_invoice", table, "clinical_invoices",
                              ["invoice_id"], ["id"])
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes(table)}
    if f"ix_{table}_invoice_id" not in indexes:
        op.create_index(f"ix_{table}_invoice_id", table, ["invoice_id"], unique=True)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table in ("lab_orders", "radiology_orders"):
        if inspector.has_table(table):
            _add_billing_columns(table)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table in ("radiology_orders", "lab_orders"):
        if not inspector.has_table(table):
            continue
        columns = _columns(inspector, table)
        if "invoice_id" in columns:
            op.drop_index(f"ix_{table}_invoice_id", table_name=table)
            op.drop_constraint(f"fk_{table}_invoice", table, type_="foreignkey")
            op.drop_column(table, "invoice_id")
        if "charge_amount" in columns:
            op.drop_column(table, "charge_amount")
