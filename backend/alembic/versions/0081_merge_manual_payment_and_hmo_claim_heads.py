"""Merge the manual-payment and HMO-claim migration branches.

Both revisions extend the same clinical release-control baseline and can be
applied in either order.  This merge revision restores a single Alembic head.
"""


revision = "0081_merge_manual_payment_and_hmo_claim_heads"
down_revision = (
    "0080_manual_clinical_payment_verification",
    "0080_hmo_claim_remittance",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
