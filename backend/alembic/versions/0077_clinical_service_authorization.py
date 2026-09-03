"""Add payment/coverage authorizations for protected clinical services.

The migration intentionally does not auto-authorize legacy orders.  Existing
clinical data must be reconciled by the hospital instead of silently granting
access based on an incomplete historical invoice state.
"""

from alembic import op
import sqlalchemy as sa


revision = "0077_clinical_service_authorization"
down_revision = "0076_diagnostic_test_catalog_and_workflow"
branch_labels = None
depends_on = None


def audit_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "lab_order_items",
        *audit_columns(),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("lab_order_id", sa.Uuid(), sa.ForeignKey("lab_orders.id"), nullable=False),
        sa.Column("test_catalog_id", sa.Uuid(), sa.ForeignKey("diagnostic_tests.id"), nullable=True),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("test_name", sa.String(length=160), nullable=False),
        sa.Column("test_code", sa.String(length=60), nullable=True),
        sa.Column("specimen_type", sa.String(length=80), nullable=True),
        sa.Column("instructions", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="ordered"),
        sa.Column("result", sa.Text(), nullable=True),
        sa.Column("result_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("resulted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("lab_order_id", "line_number"),
    )
    op.create_index("ix_lab_order_items_tenant_id", "lab_order_items", ["tenant_id"])
    op.create_index("ix_lab_order_items_lab_order_id", "lab_order_items", ["lab_order_id"])

    op.create_table(
        "service_authorizations",
        *audit_columns(),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("encounter_id", sa.Uuid(), sa.ForeignKey("encounters.id"), nullable=True),
        sa.Column("service_type", sa.String(length=40), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("clinical_invoice_id", sa.Uuid(), sa.ForeignKey("clinical_invoices.id"), nullable=True, unique=True),
        sa.Column("pharmacy_invoice_id", sa.Uuid(), sa.ForeignKey("pharmacy_invoices.id"), nullable=True, unique=True),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="pending"),
        sa.Column("authorization_source", sa.String(length=30), nullable=True),
        sa.Column("authorized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.UniqueConstraint("tenant_id", "service_type", "service_id"),
    )
    op.create_index("ix_service_authorizations_tenant_id", "service_authorizations", ["tenant_id"])
    op.create_index("ix_service_authorizations_encounter_id", "service_authorizations", ["encounter_id"])
    op.create_index("ix_service_authorizations_service_id", "service_authorizations", ["service_id"])

    op.create_table(
        "emergency_care_overrides",
        *audit_columns(),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("service_authorization_id", sa.Uuid(), sa.ForeignKey("service_authorizations.id"), nullable=False, unique=True),
        sa.Column("invoked_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("billing_status", sa.String(length=30), nullable=False, server_default="reconciliation_due"),
        sa.Column("reconciled_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconciliation_note", sa.Text(), nullable=True),
    )
    op.create_index("ix_emergency_care_overrides_tenant_id", "emergency_care_overrides", ["tenant_id"])
    op.create_index("ix_emergency_care_overrides_invoked_by", "emergency_care_overrides", ["invoked_by"])
    op.create_index("ix_emergency_care_overrides_service_authorization_id", "emergency_care_overrides", ["service_authorization_id"])

    op.create_table(
        "clinical_payment_attempts",
        *audit_columns(),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("service_authorization_id", sa.Uuid(), sa.ForeignKey("service_authorizations.id"), nullable=False),
        sa.Column("provider", sa.String(length=30), nullable=False, server_default="paystack"),
        sa.Column("provider_reference", sa.String(length=160), nullable=False, unique=True),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="NGN"),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="initialized"),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_clinical_payment_attempts_tenant_id", "clinical_payment_attempts", ["tenant_id"])
    op.create_index("ix_clinical_payment_attempts_service_authorization_id", "clinical_payment_attempts", ["service_authorization_id"])
    op.create_index("ix_clinical_payment_attempts_provider_reference", "clinical_payment_attempts", ["provider_reference"])

    op.create_table(
        "payment_webhook_receipts",
        *audit_columns(),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=True),
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("event_key", sa.String(length=128), nullable=False, unique=True),
        sa.Column("provider_reference", sa.String(length=160), nullable=True),
        sa.Column("event_type", sa.String(length=80), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("processing_status", sa.String(length=30), nullable=False, server_default="received"),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_payment_webhook_receipts_tenant_id", "payment_webhook_receipts", ["tenant_id"])
    op.create_index("ix_payment_webhook_receipts_event_key", "payment_webhook_receipts", ["event_key"])
    op.create_index("ix_payment_webhook_receipts_provider_reference", "payment_webhook_receipts", ["provider_reference"])


def downgrade() -> None:
    for index in ("ix_payment_webhook_receipts_provider_reference", "ix_payment_webhook_receipts_event_key", "ix_payment_webhook_receipts_tenant_id"):
        op.drop_index(index, table_name="payment_webhook_receipts")
    op.drop_table("payment_webhook_receipts")
    for index in ("ix_clinical_payment_attempts_provider_reference", "ix_clinical_payment_attempts_service_authorization_id", "ix_clinical_payment_attempts_tenant_id"):
        op.drop_index(index, table_name="clinical_payment_attempts")
    op.drop_table("clinical_payment_attempts")
    for index in ("ix_emergency_care_overrides_service_authorization_id", "ix_emergency_care_overrides_invoked_by", "ix_emergency_care_overrides_tenant_id"):
        op.drop_index(index, table_name="emergency_care_overrides")
    op.drop_table("emergency_care_overrides")
    for index in ("ix_service_authorizations_service_id", "ix_service_authorizations_encounter_id", "ix_service_authorizations_tenant_id"):
        op.drop_index(index, table_name="service_authorizations")
    op.drop_table("service_authorizations")
    for index in ("ix_lab_order_items_lab_order_id", "ix_lab_order_items_tenant_id"):
        op.drop_index(index, table_name="lab_order_items")
    op.drop_table("lab_order_items")
