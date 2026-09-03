# Clinical Go-Live Runbook

This runbook is for the tenant owner, clinical lead, billing lead, privacy officer,
and deployment operator. It does not replace local legal, safety, or regulatory
approval.

## 1. Release preflight

Run from the production API environment after loading secret-manager values:

```bash
../scripts/production_readiness.sh
```

It verifies the production environment, PostgreSQL migration reachability, secret
configuration, host/CORS restrictions, Redis, metrics protection, and—when
`API_BASE_URL` is set—liveness, readiness, and metrics access. It never prints a
secret. Do not deploy when it exits non-zero.

Before each release:

- Apply and record `alembic upgrade head`; capture the prior image digest and the
  Alembic revision for rollback.
- Confirm `/health/live` and `/health/ready` both return 200 after deployment.
- Configure the monitoring system to alert on readiness failure, elevated 5xx
  responses from `/metrics`, backup failure, failed synchronization, and low disk
  capacity on store nodes.
- Require a deployment operator and clinical lead to approve the release window.

## 2. Backup and recovery

Before a schema or clinical-workflow release, create and test a backup:

```bash
BACKUP_DIRECTORY=/secure/backups scripts/backup_postgres.sh
BACKUP_FILE=/secure/backups/superstore_YYYYMMDDTHHMMSSZ.dump scripts/verify_backup.sh
```

Perform a restore drill at least quarterly into an isolated PostgreSQL database.
Only then use the destructive recovery command:

```bash
CONFIRM_RESTORE=YES BACKUP_FILE=/secure/backups/superstore_YYYYMMDDTHHMMSSZ.dump \
  DATABASE_NAME=superstore_restore scripts/restore_postgres.sh
```

Keep backups encrypted, access-controlled, and outside the application host. Record
the restore duration and confirm the recovered tenant, audit records, clinical
invoices, laboratory orders, and pharmacy stock are present.

## 3. Access and audit approval

The tenant owner must review the following before staff begin real work:

| Role | Must have | Must not have unless explicitly assigned |
| --- | --- | --- |
| Doctor | clinical chart, orders, review of own results | billing approval and role administration |
| Nurse | patient and nursing documentation | laboratory validation and billing approval |
| Laboratory technician | laboratory performance | patient-result release, billing approval |
| Billing officer | payment/HMO verification | clinical documentation or result validation |
| Hospital administrator | operational management | platform administration |

- Review branch assignments for every user; remove inactive staff and shared
  accounts.
- Enable MFA for privileged users and confirm forced password changes for invited
  users.
- Review `audit_events`, `clinical_access_events`, failed authentication events,
  payment-verification events, HMO verification events, and emergency overrides at
  least weekly during the first month.
- Define the responsible officer, review cadence, escalation channel, and retention
  period before launch.

## 4. Tenant configuration acceptance

For each tenant, an owner or hospital administrator must configure and sign off:

- Branches, licensed Hospital/Laboratory/Pharmacy modules, clinical users, and
  branch scope.
- Consultation fee at `/hospital/billing-settings`.
- Payment collection at `/settings/payment`.
- HMO provider rules at `/settings/hmo`, including pre-authorization requirements.
- Laboratory catalogue, pharmacy products/batches, and cash or accounting accounts.

## 5. Staff acceptance test

Run this in a non-production tenant using named test users. Record the tester,
time, evidence, and outcome for every row.

| Workflow | Expected outcome |
| --- | --- |
| Appointment without clearance | Cannot assign or check in clinician. |
| Paid consultation | Billing payment releases the appointment; clinician can assign and check in. |
| Emergency consultation | Documented override releases care; reconciliation remains due. |
| HMO service | Only configured provider/evidence is accepted; co-pay plus cover must equal the invoice; pre-auth is enforced when required. |
| Lab order | Unpaid order cannot collect/process/result; after authorization it follows collect → process → result → validate → clinician review. |
| Patient lab portal | Patient cannot see a lab result until clinician review. |
| Pharmacy | Unpaid prescription cannot dispense; authorized invoice permits dispensing and posts stock/COGS. |
| Tenant isolation | A user from Tenant A cannot open Tenant B’s patient, payment, HMO, or inventory record. |
| Audit trail | Payment, HMO verification, result validation/review, and emergency override create audit evidence. |
| Backup recovery | A verified backup restores successfully to an isolated database. |

The clinical lead, billing lead, and tenant owner must sign the completed evidence
before production data is accepted.

## 6. First-week operations

- Review failed payments, HMO worklist, emergency overrides, unreviewed results,
  critical stock/expiry alerts, and synchronization failures at least daily.
- Verify the previous night's backup and the availability of its off-host copy.
- Hold a daily triage with the clinical lead, billing lead, and support owner until
  the acceptance issues are closed.
- Treat patient-safety, privacy, payment-release, and tenant-isolation defects as
  launch blockers; use the documented rollback and recovery process.
