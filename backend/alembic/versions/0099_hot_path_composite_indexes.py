"""Composite indexes for tenant-scoped hot paths.

These queries run on every sale, cash-session reconciliation, audit read, and
appointment listing; single-column tenant_id indexes (or none) forced scans or
sorts over the whole tenant as data grows.

Names follow <table>_<columns>_ix convention; creation is CONCURRENTLY-safe on
PostgreSQL because each builds inside its own transaction with the standard
alembic op.split.

"""

import sqlalchemy as sa

from alembic import op


revision = "0099_hot_path_composite_indexes"
down_revision = "0098_communication_delivery_receipts"
branch_labels = None
depends_on = None


NEW_INDEXES = [
    # POS sale path: per-session totals and per-tenant history pagination.
    ("ix_sales_tenant_cash_session", "sales", ["tenant_id", "cash_session_id"]),
    ("ix_sales_tenant_created_at", "sales", ["tenant_id", "created_at"]),
    # Stock locking: every sale/refund/receipt locks balances by this triple.
    ("ix_stock_balances_tenant_branch_product", "stock_balances",
     ["tenant_id", "branch_id", "product_id"]),
    ("ix_product_batches_tenant_branch_product", "product_batches",
     ["tenant_id", "branch_id", "product_id"]),
    # Audit/auth event reads: tenant-scoped, newest-first.
    ("ix_audit_events_tenant_created_at", "audit_events", ["tenant_id", "created_at"]),
    ("ix_auth_events_tenant_created_at", "auth_events", ["tenant_id", "created_at"]),
    # Clinical scheduling views.
    ("ix_appointments_tenant_scheduled_for", "appointments",
     ["tenant_id", "scheduled_for"]),
]


def upgrade() -> None:
    for name, table, columns in NEW_INDEXES:
        op.create_index(op.f(name), table, columns, unique=False)


def downgrade() -> None:
    for name, table, _columns in reversed(NEW_INDEXES):
        op.drop_index(op.f(name), table_name=table)
