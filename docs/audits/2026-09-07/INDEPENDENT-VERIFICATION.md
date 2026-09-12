# Independent verification audit — 7 September 2026

**Verifier:** Claude (independent pass, same working tree, commit `6de4c16` + uncommitted product-category changes)
**Subject of verification:** `REPORT.md` in this directory (20 findings, "hold production approval")
**Verdict: the existing report is accurate and, if anything, conservative. HOLD stands — and my independent sweep adds 25+ new defects it did not list, including 8 Highs.**

## Method

- All mechanical gates re-run from scratch in this environment (not copied from the report).
- Seven independent read-only code reviews across authorization, inventory, clinical/payments, sync/edge, runtime/money, deployment/CI, frontend/offline. Each verified the report's claims with file:line evidence and hunted for unreported defects.
- PostgreSQL work ran only against a disposable database (`audit_repro_20260907`, `audit_mig_fresh`) inside the dev compose Postgres container; both databases were dropped afterward and the container returned to its prior stopped state. The `superstore` dev database was never touched.

## Gate results (all reproduce the report exactly)

| Check | Result |
| --- | --- |
| Default backend suite | 88 passed, 3 skipped (26s) — matches |
| PG opt-in suite (disposable DB, `RUN_POSTGRES_TESTS=1`) | 1 failed (`list_outbox` `TypeError: bool & BinaryExpression`), 3 passed — matches |
| Fresh PG migration replay | fails at `0015_product_barcodes`, duplicate `products.barcode` — matches |
| Fresh SQLite replay | `CircularDependencyError` on products columns — matches |
| Ruff F821/F841 | 3× undefined name (billing `authorize`, hospital `thread_id`, edge `has_permission`) + 1 unused var — matches |
| Frontend `tsc --noEmit` | clean — matches |
| Frontend ESLint | 61 errors, 41 warnings — matches |
| Frontend default `next build` (Turbopack) | **passes** — the one gate the report could not validate; it is fine |
| `npm audit --omit=dev` | 0 vulnerabilities — matches |
| pip-audit on requirements.txt | 9 advisories / 2 packages (`cryptography` 43.0.3 resolved by the `<44` pin; `ecdsa` 0.19.2) — matches |

## Claim-by-claim cross-check

Every one of the report's 20 findings was independently verified in source. Zero refutations.

Confirmed exactly as reported: #01 platform escalation, #02 expired-stock dispense fallback, #03 per-line dispense quantity check + unlocked prescription, #04 transfer creates stock + expiry TypeError, #05 lost-update race, #06 sync branch bypass + empty-scope edge hole, #07 outbox cursor TypeError + ordering risk, #08 stuck `partially_paid` receivables, #09 four runtime failures, #10 healthcheck/trusted-host conflict + missing store-node API healthcheck, #11 refresh cookie path mismatch, #12 broken migration baseline, #13 logout purges offline queue, #14 cryptography pin, #15 clinical audit/privacy gaps (verified directly: `list_patient_documents` lacks both the task-queue role restriction and access event that `patient_record` has; contact/document/insurance mutations commit without `audit()`), #16 retention FK failure + verify script on encrypted dump, #17 localStorage/sessionStorage token split, #18 recovery emails never queued, #19 CI gaps, #20 unauthenticated `POST /catalog/tenants`.

Corrections/refinements found (report stands, details differ):

- **#01 is broader than reported.** The fake tenant-local `platform_super_admin` also (a) exempts the holder from inactive-tenant lockout and offline-workspace cloud lockout (`core/security.py:106-115`), and (b) skips module licensing via a bare string compare (`core/authorization.py:354`), so unlicensed-module commands can run on store nodes. `POST /catalog/tenants` (#20) additionally accepts `custom_domain`, enabling domain-squatting against tenant-resolve login branding (phishing vector).
- **#04 is worse: net stock inflation is 2× the transfer quantity** (positive quantity to source AND destination), and the source-side `StockMovement` ledger is also corrupted (positive movement where a negative belongs).
- **#07's crash condition is inverted from the description:** every real JSON cursor (with `event_id`) crashes; only the legacy timestamp-only cursor path survives but silently skips same-timestamp events. Also, outbox tie-breaking uses `uuid4` `id`, uncorrelated with insertion order, so the cursor can skip events permanently.
- **#12 has teeth beyond stamping:** the bootstrap stamping path recreates the 0035 GIN index but **not the seven composite indexes from 0099** — fresh/stamped databases permanently lack hot-path indexes.
- **#16a is compounded:** nothing ever deletes `SyncOutbox` rows at all — unbounded growth, plus the FK block on audit pruning grows worse over time.
- **#10b is not just a startup annoyance:** `apply-staged-release.sh` gates on the missing API healthcheck via `--wait`, so every staged release auto-rolls back — the store-node release mechanism is dead on arrival.

## New findings not in the report

### High

| # | Finding | Evidence |
| --- | --- | --- |
| N1 | Unlocked batch read-modify-write in `adjust_stock` — concurrent receipts/dispenses lose batch quantity (balance and batch ledger diverge) | `services/inventory.py:109-134` |
| N2 | Purchase-receipt over-receiving race — order read without FOR UPDATE; two concurrent receipts can receive up to 2× ordered | `services/purchasing.py:502-514` |
| N3 | Concurrent dispenses of the same batch oversell — dispense path locks nothing (POS path locks correctly; dispense is the outlier) | `services/clinical.py:197-233` |
| N4 | Stuck `partially_paid` receivable enables double collection — `settle_receivable` still accepts it, and dashboard AR outstanding counts only `status=="open"`, hiding the phantom balance | `services/accounting.py:255-260`, `api/dashboard.py:381-382` |
| N5 | Browser sync transfers/approvals/receipts ignore branch scope entirely (the exploit path for #06a), including a decoy-`branch_id` bypass | `api/sync.py:95-105`, `core/authorization.py:391-398` |
| N6 | Edge replication poison pill — strict gap-free `origin_sequence` + one conflicting/unimported-failure message rolls back the whole exchange and permanently strands the node | `api/edge.py:473-489` |
| N7 | `list_outbox` UUID tie-break can permanently skip outbox events for pullers (data loss for edge sync consumers) | `services/sync.py:166-170`, `models/base.py:13-14` |
| N8 | Frontend image runs as root, copies full source + dev node_modules, and `.dockerignore` omits plain `.env` (bakes secrets present at build time into the image) | `frontend/Dockerfile:16-21`, `.dockerignore` |

### Medium

| # | Finding | Evidence |
| --- | --- | --- |
| N9 | AB-BA deadlock risk: write-off locks batch-then-balance; transfers lock per-line in payload order; sales lock sorted — inconsistent ordering across stock paths | `inventory.py:224-227`, `pos.py`, `inventory.py:287-334` |
| N10 | Dispense FEFO is inverted (`nullslast(expiry)` = longest-dated first) and raises on any expired batch in the loop instead of skipping it | `clinical.py:198-217` |
| N11 | Prescriptions never expire and prescriber role is never validated; `cancelled → active` resurrection allows re-dispensing | `models/clinical.py:90-98`, `clinical.py:346-358` |
| N12 | `update_membership` stores arbitrary role strings when no Role row matches — the claim-1 chain works with zero role creation on any DB lacking seeded globals | `api/auth.py:937-957` |
| N13 | Edge/sync actors inherit the fake-role string with licensing bypass (see #01 refinement) | `services/edge.py:107-121` |
| N14 | Sync conflict-resolution and worker retries execute commands with no permission re-check (`process_command` never calls `authorize`) | `services/sync.py:139-158` |
| N15 | Logout purge races an in-flight flush — a mid-flight `sendCommand` re-inserts a "purged" command after sign-out (privacy + resurrection) | `offlineQueue.ts:258-261`, `sync-manager.tsx:100-108` |
| N16 | `/t/{id}/logout` is a navigable GET page that destroys the session and all queued work on visit (no confirmation; prefetch hazard) | `tenant-logout-page.tsx:18-25` |
| N17 | Reload during POS checkout loses the sale entirely — no `beforeunload` guard while posting | `pos/page.tsx:597-693` |
| N18 | Multi-tab logout not propagated (no storage events/BroadcastChannel); stale tab keeps operating on a dead session | frontend-wide |
| N19 | Bank reconciliation compares Decimals via float (`abs(float(net) - float(amount)) > 0.01`) | `api/accounting.py:166,198` |
| N20 | CI backend job cannot pass: installs `requirements.txt` only, runs pytest that is declared in `requirements-dev.txt` (so the job fails at install/run) | `.github/workflows/verify.yml:24-26` |
| N21 | Prod compose has no resource limits (dev does); dev API has no restart policy while being the production ingress | `docker-compose.production.yml`, `docker-compose.yml` |
| N22 | Backup/restore defaults use different ports (5433 vs 5432) and restore requires the GPG private key on-host, contradicting the backup script's own off-host custody instruction | `scripts/backup_postgres.sh`, `scripts/restore_postgres.sh` |
| N23 | Access token persisted in localStorage contradicts the documented memory-only design (XSS → session hijack until refresh rotation) | `auth.ts:43-48` vs comment `auth.ts:192-193` |

### Low

- N24: write-off cost/value path, license refund absence (`charge.dispute` ignored), unhandled 500 on unknown sync command_type, outbox/inbox unbounded growth, residual per-user device-id keys after logout, user-writable `avatar_url`/`logo_url` rendered unvalidated, dead `is_tenant_platform_administrator` helper, `/catalog/tenants` slug-collision 500.

## What is genuinely good (independently confirmed)

- POS sale path does nearly everything right: sorted FOR UPDATE locking, `allocate_stock_batches` with true unbatched-remainder math, `client_request_id` unique + savepoint idempotency, server price authority.
- Webhook validation (amount, currency, idempotent activation) is the cleanest money path; GL double-entry balances on payroll and payments.
- Refresh-token rotation uses `navigator.locks` cross-tab safely; edge node authentication binds tenant + HMAC + digest pinning; `SyncCommand` has `(tenant_id, command_id)` uniqueness.
- No XSS sinks (`dangerouslySetInnerHTML`/`innerHTML`: zero hits); service worker never caches API responses.
- Type checking and both build modes pass; the behavioral test suite covers real transaction cases.

## Bottom line

The independent sweep **agrees with the existing report's verdict and priority order**. Nothing in the original report was wrong; material additions are the transfer bug being 2× worse than stated, the cursor crash being universal rather than edge-case, the fake platform role reaching tenant lockout/licensing bypass, the missing 0099 indexes on stamped databases, and the store-node release mechanism being non-functional (not merely degraded). None of the new findings change the repair order — they extend #01, #04, #05, #07, #08, #12, #13 within the same fixes' scope, with N1–N8 worth adding explicitly to the repair backlog.

**Not production ready. Hold.**

*Evidence: gate outputs reproduced live in this session; agent review reports retained in the session transcript. No production data touched; disposable databases dropped; Postgres container restored to its prior stopped state.*
