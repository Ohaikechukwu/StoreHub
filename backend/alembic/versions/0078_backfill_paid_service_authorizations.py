"""Backfill only historically settled clinical services into the new gate.

Unpaid, partial, cancelled, and invoice-less historical records deliberately
remain pending.  That is conservative: a billing user can reconcile them, but
no old cache or loosely-related invoice can unlock clinical content.
"""

import uuid
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa


revision = "0078_backfill_paid_service_authorizations"
down_revision = "0077_clinical_service_authorization"
branch_labels = None
depends_on = None


authorization_table = sa.table(
    "service_authorizations",
    sa.column("id", sa.Uuid()),
    sa.column("tenant_id", sa.Uuid()),
    sa.column("patient_id", sa.Uuid()),
    sa.column("encounter_id", sa.Uuid()),
    sa.column("service_type", sa.String()),
    sa.column("service_id", sa.Uuid()),
    sa.column("clinical_invoice_id", sa.Uuid()),
    sa.column("pharmacy_invoice_id", sa.Uuid()),
    sa.column("status", sa.String()),
    sa.column("authorization_source", sa.String()),
    sa.column("authorized_at", sa.DateTime(timezone=True)),
)


def _rows(connection, query: str, service_type: str, invoice_key: str) -> list[dict]:
    now = datetime.now(timezone.utc)
    return [{
        "id": uuid.uuid4(),
        "tenant_id": row["tenant_id"],
        "patient_id": row["patient_id"],
        "encounter_id": row["encounter_id"],
        "service_type": service_type,
        "service_id": row["service_id"],
        "clinical_invoice_id": row["invoice_id"] if invoice_key == "clinical_invoice_id" else None,
        "pharmacy_invoice_id": row["invoice_id"] if invoice_key == "pharmacy_invoice_id" else None,
        "status": "authorized",
        "authorization_source": "historical_settled_invoice",
        "authorized_at": now,
    } for row in connection.execute(sa.text(query)).mappings()]


def upgrade() -> None:
    connection = op.get_bind()
    lab_rows = _rows(connection, """
        SELECT lab.tenant_id, lab.patient_id, lab.encounter_id, lab.id AS service_id, invoice.id AS invoice_id
        FROM lab_orders AS lab
        JOIN clinical_invoices AS invoice ON invoice.id = lab.invoice_id
        LEFT JOIN service_authorizations AS service_auth
          ON service_auth.tenant_id = lab.tenant_id
         AND service_auth.service_type = 'lab_order'
         AND service_auth.service_id = lab.id
        WHERE invoice.status = 'paid' AND service_auth.id IS NULL
    """, "lab_order", "clinical_invoice_id")
    pharmacy_rows = _rows(connection, """
        SELECT prescription.tenant_id, prescription.patient_id, prescription.encounter_id,
               prescription.id AS service_id, invoice.id AS invoice_id
        FROM prescriptions AS prescription
        JOIN pharmacy_invoices AS invoice ON invoice.prescription_id = prescription.id
        LEFT JOIN service_authorizations AS service_auth
          ON service_auth.tenant_id = prescription.tenant_id
         AND service_auth.service_type = 'prescription'
         AND service_auth.service_id = prescription.id
        WHERE invoice.status = 'paid' AND service_auth.id IS NULL
    """, "prescription", "pharmacy_invoice_id")
    if lab_rows:
        op.bulk_insert(authorization_table, lab_rows)
    if pharmacy_rows:
        op.bulk_insert(authorization_table, pharmacy_rows)


def downgrade() -> None:
    op.execute(sa.text("""
        DELETE FROM service_authorizations
        WHERE authorization_source = 'historical_settled_invoice'
    """))
