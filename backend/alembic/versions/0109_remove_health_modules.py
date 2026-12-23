"""Remove Hospital, Laboratory and Pharmacy modules.

Drops every health table (leaf children first so foreign keys never block),
removes the pharmacy-only product columns (service_area, controlled), the
patient link on users, and the health permissions/roles left behind in RBAC.

Users whose membership pointed at a removed health role fall back to the
basic "staff" role so nobody is stranded without an active membership.
"""
import sqlalchemy as sa

from alembic import op

revision = "0109_remove_health_modules"
down_revision = "0108_stock_resets"
branch_labels = None
depends_on = None


# Ordered from leaf tables to their ancestors so foreign keys never block a
# drop on PostgreSQL. The order was derived from the live FK dependency graph
# and verified with a topological-sort sanity check.
HEALTH_TABLES = [
    "clinical_access_events",
    "clinical_payment_attempts",
    "consultation_fee_policies",
    "consultation_notes",
    "controlled_drug_logs",
    "dispense_lines",
    "dispenses",
    "emergency_care_overrides",
    "emergency_visits",
    "hmo_service_coverages",
    "internal_conversation_participants",
    "internal_messages",
    "internal_notifications",
    "lab_order_items",
    "lab_quality_controls",
    "lab_specimens",
    "maternity_records",
    "medication_administrations",
    "newborn_records",
    "nursing_notes",
    "patient_allergies",
    "patient_arrivals",
    "patient_communications",
    "patient_contacts",
    "patient_documents",
    "patient_insurance",
    "patient_portal_dependent_access",
    "patient_portal_submissions",
    "patient_problems",
    "patient_refill_requests",
    "patient_telemedicine_visits",
    "patient_wallet_transactions",
    "patient_wallets",
    "patient_wellness_goals",
    "payment_webhook_receipts",
    "prescription_lines",
    "provider_schedules",
    "radiology_orders",
    "referrals",
    "service_authorizations",
    "theatre_bookings",
    "treatment_plans",
    "vital_signs",
    "appointments",
    "internal_conversations",
    "lab_orders",
    "pharmacy_invoices",
    "clinical_invoices",
    "diagnostic_tests",
    "insurance_claims",
    "prescriptions",
    "admissions",
    "beds",
    "encounters",
    "patients",
    "wards",
]

HEALTH_ROLE_NAMES = [
    "pharmacy_manager", "pharmacist", "pharmacy_technician", "hospital_administrator",
    "doctor", "nurse", "laboratory_technician", "radiology_technician",
    "patient", "hospital_billing_officer",
]


def _has_table(inspector, table: str) -> bool:
    return table in inspector.get_table_names()


def _has_column(inspector, table: str, column: str) -> bool:
    return column in {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # users.patient_id holds a foreign key into the health tables, so the
    # column must go before any table drop (SQLite also requires its index
    # to be dropped first).
    if _has_column(inspector, "users", "patient_id"):
        if _has_index(inspector, "users", "ix_users_patient_id"):
            op.drop_index("ix_users_patient_id", table_name="users")
        op.drop_column("users", "patient_id")

    for table in HEALTH_TABLES:
        if _has_table(inspector, table):
            op.drop_table(table)

    if _has_column(inspector, "products", "service_area"):
        if _has_index(inspector, "products", "ix_products_service_area"):
            op.drop_index("ix_products_service_area", table_name="products")
        op.drop_column("products", "service_area")
    if _has_column(inspector, "products", "controlled"):
        op.drop_column("products", "controlled")

    # RBAC cleanup: permission codes that only the health modules used.
    bind.execute(sa.text(
        "DELETE FROM membership_permissions WHERE permission_id IN "
        "(SELECT id FROM permissions WHERE code LIKE 'hospital.%' OR code LIKE 'pharmacy.%' "
        "OR code = 'patient.portal.access')"))
    bind.execute(sa.text(
        "DELETE FROM role_permissions WHERE permission_id IN "
        "(SELECT id FROM permissions WHERE code LIKE 'hospital.%' OR code LIKE 'pharmacy.%' "
        "OR code = 'patient.portal.access')"))
    bind.execute(sa.text(
        "DELETE FROM permissions WHERE code LIKE 'hospital.%' OR code LIKE 'pharmacy.%' "
        "OR code = 'patient.portal.access'"))

    # Health system roles: move their members to basic staff access first so
    # the tenant_memberships foreign key never blocks the delete.
    role_names = ", ".join(f"'{name}'" for name in HEALTH_ROLE_NAMES)
    bind.execute(sa.text(
        f"UPDATE tenant_memberships SET role_id = NULL, role = 'staff' WHERE role_id IN "
        f"(SELECT id FROM roles WHERE name IN ({role_names}))"))
    bind.execute(sa.text(
        f"DELETE FROM role_permissions WHERE role_id IN "
        f"(SELECT id FROM roles WHERE name IN ({role_names}))"))
    bind.execute(sa.text(
        f"DELETE FROM roles WHERE name IN ({role_names})"))


def _has_index(inspector, table: str, index: str) -> bool:
    return index in {idx["name"] for idx in inspector.get_indexes(table)}


def downgrade() -> None:
    # Health tables held patient clinical data; restoring them requires the
    # pre-migration backup, not a schema-only reversal.
    raise NotImplementedError("health module removal is not reversible without a data backup")
