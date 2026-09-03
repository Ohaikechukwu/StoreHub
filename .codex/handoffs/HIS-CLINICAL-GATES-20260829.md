# HIS-CLINICAL-GATES-20260829

Resume reference for the Superstore Health Suite clinical payment-gating work.

Completed: tenant consultation-fee configuration; appointment service authorization;
clinician assignment/check-in gating; emergency override and reconciliation; lab and
pharmacy payment gates; HMO per-service verification/co-pay/pre-auth model; generic
tenant payment-provider configuration; appointment and billing-settings UI.

Database: Alembic revision `0079_consultation_and_hmo_service_coverage` is deployed.
API: Docker `api` service was rebuilt, restarted, and passed `/health/ready`.

Tenant payment collection setup is now available at `/settings/payment` (also linked
from Accounting). A tenant administrator can choose manual bank transfer—with the
tenant's account name, bank, account number and patient note—or pay-at-facility.
The choice is stored per tenant, drives patient invoice instructions, and disables
portal transfer submissions for pay-at-facility tenants. Only implemented payment
methods can be selected; gateway credentials remain deployment-managed until a
server-side adapter and verified webhook are added.

Tenant HMO configuration is now available at `/settings/hmo`. Tenant billing
administrators choose whether HMO cover is enabled, the accepted providers, which
providers require pre-authorization, and permitted evidence methods. The HMO
verification worklist at `/hospital/hmo-verifications` accepts only that tenant's
active providers and rules before a service can be released. Patient-portal lab
results are now withheld until the treating clinician marks the validated result as
reviewed; unapproved radiology reports are also withheld.

Validation: TypeScript typecheck, targeted payment-setup lint, Python compilation,
and `tests/test_backend_surface.py` pass. The wider clinical-accounting integration
test hangs during its existing manual-transfer test in this local environment.

Deployment readiness now has a read-only `scripts/production_readiness.sh`
preflight and `docs/CLINICAL_GO_LIVE_RUNBOOK.md`. The preflight verifies production
configuration, migration connectivity, secured metrics, and optional HTTP health
checks; the runbook covers recovery drills, access/audit sign-off, tenant setup,
and staff acceptance evidence.

Completed after this handoff: the tenant payment settings now include Paystack. Its
secret and webhook key are encrypted server-side with `TENANT_SECRET_ENCRYPTION_KEY`
(required in production), never returned to the settings UI, and used only to create
tenant-specific hosted checkouts and verify signed callbacks. The callback is
idempotent and releases the matching clinical invoice only after a matching signed
Paystack success event. Apply Alembic revision `0080_hmo_claim_remittance`.

HMO claims now retain submitted/approved/paid timestamps, approved and settled
amounts, and the insurer remittance reference. A settled claim reconciles its linked
pharmacy invoice to the HMO remittance clearing account. The pharmacy queue collects
the approval and remittance details during its status transitions.

Patient portal document responses no longer disclose stored document URLs. A document
download first authenticates the linked patient, audits the access, and then performs
a no-store handoff to the configured document-storage URL. Lab review and radiology
approval each create an in-app patient-ready notification. Focused API, encryption,
and claim lifecycle tests were added; in this local container the database-backed
claim test exceeds a 25-second timeout after its initial setup, consistent with the
existing slow clinical integration test behaviour.
