**Superstore Health Suite — system audit, 7 September 2026**

**Assessment: hold production approval.** The application has substantial functional breadth and useful security foundations, but confirmed defects affect platform isolation, dispensing controls, stock integrity, financial balances, synchronization, and deployment. Passing the default test suite currently provides insufficient assurance for these workflows.

Audited the working tree based on commit `6de4c16`, including the existing uncommitted product-category changes. Application code and existing user changes were left intact. This directory contains the audit deliverables only.

**Scope and verification**

Reviewed backend routes, authentication and authorization, core transaction services, clinical access, browser sessions and offline queues, edge replication, migrations, dependencies, containers, backup/retention scripts, and CI. The route inventory contains 163 GET handlers and 226 mutation handlers; the backend has 91 test functions. Review was risk-based, not an assertion that every path was exhaustively exercised.

| Check | Result |
| --- | --- |
| Default backend suite | **88 passed, 3 skipped**, 31.14 seconds |
| Normally skipped PostgreSQL sync tests | **1 passed, 1 failed**; second cursor pull crashes |
| Isolated application reproductions | Confirmed escalation, branch bypass, stock creation during transfer, expired-stock dispensing, excess dispensing, receivable mismatch, dated-transfer failure |
| Isolated PostgreSQL reproductions | Confirmed lost stock updates, audit deletion blocked by foreign key, cursor exception |
| Fresh PostgreSQL migrations | **Failed at `0015_product_barcodes`**, duplicate `products.barcode` |
| Fresh SQLite migrations | Also failed; circular column dependency during migration replay |
| Python compilation | Passed; compilation does not catch the runtime name/keyword failures below |
| Focused Python lint | **4 definite runtime defects**: three undefined names and one duplicated keyword |
| Frontend TypeScript | Passed |
| Frontend ESLint | **61 errors, 41 warnings** |
| Frontend production build | Passed in a temporary copy using `next build --webpack`; the default Turbopack build was not validated |
| Frontend production dependency audit | No reported advisories (`npm audit --omit=dev`) |
| Backend manifest dependency audit | **9 advisory records, 7 distinct IDs, 2 packages** |
| Whitespace validation | `git diff --check` passed |

All database mutations used synthetic data in in-memory SQLite or disposable PostgreSQL databases. PostgreSQL 18.6 was available locally; the deployment files specify PostgreSQL 16, so this is not an exact production-version certification. The temporary server was stopped after testing. No production database was altered, no real payment or communication was sent, and no application deployment was performed.

The existing virtual environment differs from the manifest: `cryptography` is 50.0.0, outside the declared `<44` bound; `redis`, `boto3`, and `twilio` are absent. Consequently, the passing local suite and the manifest dependency audit describe different dependency installations. Live production exposure, browser interaction/accessibility, provider delivery, full store-node recovery, container vulnerability scans, load testing, and jurisdiction-specific clinical/payroll rules remain unverified.

**Findings, ordered by repair priority**

**01 — Critical: a tenant owner can become a platform super administrator. Reproduced through HTTP handlers.**

[`services/rbac.py`](/home/ikechukwu/superstore-health-suite/backend/app/services/rbac.py:127) accepts a tenant-local role named `platform_super_admin`. [`update_membership`](/home/ikechukwu/superstore-health-suite/backend/app/api/auth.py:948) prevents assignment of platform roles only when `role.is_global` is true. The [platform guard](/home/ikechukwu/superstore-health-suite/backend/app/core/security.py:139) checks the role name alone. Cross-tenant login support also identifies platform membership by name in [`services/auth.py`](/home/ikechukwu/superstore-health-suite/backend/app/services/auth.py:34).

An ordinary synthetic owner created the local role with **zero permission grants**, assigned it to themselves, and called `GET /api/v1/platform/tenants`. All three operations returned 200, and another tenant was visible. The existing owner access token was sufficient because current membership is reloaded. This breaches the platform/tenant boundary and exposes the other platform management routes guarded the same way.

Reserve platform role names; validate platform privilege against a trusted global role identity and scope at every entry point. Review existing tenant-local platform-named roles and memberships before considering this repaired. Add an HTTP regression test beginning with an ordinary owner and ending at a platform endpoint.

**02 — High: non-controlled medicines can be dispensed when the only stock is expired. Reproduced.**

[`dispense_prescription`](/home/ikechukwu/superstore-health-suite/backend/app/services/clinical.py:203) first filters expired batches, but its fallback at line 223 treats insufficient valid batch stock as unbatched stock. It does not subtract the tracked expired quantity from the aggregate balance.

With ten units entirely in an expired batch, dispensing without selecting a batch succeeded. The aggregate balance fell while the expired batch remained at ten, and the dispense lines had no batch identity. This defeats the expiry control and breaks traceability. Use the same validated FEFO allocation service as POS; allow unbatched allocation only for a proven unbatched remainder.

**03 — High: duplicate dispense lines exceed the prescribed quantity. Reproduced.**

[`services/clinical.py:186`](/home/ikechukwu/superstore-health-suite/backend/app/services/clinical.py:186) compares each requested line independently to the full prescription quantity. A prescription for two units accepted two separate two-unit dispense lines, producing four dispensed units. The prescription is also read without a row lock before changing its status, leaving a separate concurrent-dispensing risk that was not load-tested.

Aggregate quantities by prescription line/product, account for prior dispenses, reject invalid duplication, and lock the prescription while validating and posting the dispense. Verify sequential and concurrent submissions.

**04 — High: transfers manufacture stock and dated batches can crash transfers. Reproduced.**

[`transfer_stock`](/home/ikechukwu/superstore-health-suite/backend/app/services/inventory.py:317) sends a positive quantity to both source and destination. Starting with source=10 and destination=0, a transfer of three ended at **source=13, destination=3**, instead of 7 and 3.

It also forwards `expiry_date` as a Python date to the destination. When creating a new batch, [`adjust_stock`](/home/ikechukwu/superstore-health-suite/backend/app/services/inventory.py:119) passes that value to `date.fromisoformat`, producing `TypeError: fromisoformat: argument must be str`.

Deduct from the source, normalize date handling, and verify total quantity, batch identity, cost, and atomic rollback across both branches. Inspect any historic transfers for inflated balances before relying on inventory reports.

**05 — High: simultaneous stock adjustments lose updates. Reproduced on PostgreSQL.**

[`get_balance`](/home/ikechukwu/superstore-health-suite/backend/app/services/inventory.py:22) reads without a row lock, and [`adjust_stock`](/home/ikechukwu/superstore-health-suite/backend/app/services/inventory.py:102) writes a calculated absolute balance. Two transactions reading ten before adding two and three produced movement records totaling **15**, but a final balance of **13**. The reproduction deliberately synchronized the reads to exercise a valid concurrent interleaving.

Some sale paths take locks first, but receipt and other callers cannot rely on that protection. Make the shared mutation enforce locking or an atomic conditional update, handle concurrent creation of missing balances, and acquire multiple stock locks in a consistent order. PostgreSQL's [locking documentation](https://www.postgresql.org/docs/17/explicit-locking.html) explains the required transaction-scoped protection.

**06 — High: browser sync bypasses branch restrictions. Reproduced; an additional edge variant is visible in source.**

[`sync/push`](/home/ikechukwu/superstore-health-suite/backend/app/api/sync.py:95) checks only a literal `payload.branch_id`. Transfer commands use `source_branch_id` and `destination_branch_id`; purchase approvals/receipts identify an order. The shared services enforce tenant ownership but do not receive the actor's branch scope.

A user restricted to a third branch received 403 from the direct transfer endpoint but **accepted** from sync for the same out-of-scope transfer. Resolve all affected resources and enforce identical authorization for direct, sync, retry, and edge paths.

Separately, [`edge_actor`](/home/ikechukwu/superstore-health-suite/backend/app/services/edge.py:122) can return an empty intersection of node and membership branches; [`apply_edge_command`](/home/ikechukwu/superstore-health-suite/backend/app/services/edge.py:216) skips its branch guard when that set is empty. An explicitly empty allowed scope must not mean unrestricted access. This edge variant was source-traced, not separately exercised end to end.

**07 — High: subsequent sync pulls crash. Reproduced by an existing PostgreSQL test.**

[`list_outbox`](/home/ikechukwu/superstore-health-suite/backend/app/services/sync.py:166) combines a Python boolean with a SQLAlchemy expression using `&`. Any decoded cursor reaches `TypeError: unsupported operand type(s) for &: 'bool' and 'BinaryExpression'`. The existing `test_audit_event_is_published_to_cursor_outbox` fails when PostgreSQL testing is enabled.

Construct the conditional SQL expression explicitly and make the PostgreSQL suite mandatory. After the crash is repaired, also test transactions committing out of timestamp order: a creation-time cursor needs a strategy to avoid skipping late commits. That ordering concern was identified but not independently demonstrated past the current exception.

**08 — High: partial clinical payments leave receivables incorrect. Reproduced for pharmacy; same code defect in hospital billing.**

[`pay_pharmacy_invoice`](/home/ikechukwu/superstore-health-suite/backend/app/services/clinical.py:446) and [`pay_clinical_invoice`](/home/ikechukwu/superstore-health-suite/backend/app/services/hospital.py:1021) update the linked receivable only if its status is `open`. The first partial payment changes it to `partially_paid`, so later payments no longer update it.

For an invoice of 100 paid as 40 then 60, the invoice was fully paid while the receivable still showed **40 received and `partially_paid`**. Include partially paid records, lock the settlement target, and reconcile existing invoice/subledger differences. Add tests comparing invoice, receivable, and journal totals after every installment.

**09 — High: four operational paths contain definite runtime failures. Source and focused lint confirmed.**

| Location | Failure and effect |
| --- | --- |
| [License checkout](/home/ikechukwu/superstore-health-suite/backend/app/api/billing.py:191) | Calls an unimported `authorize`; checkout fails before reaching either payment provider. |
| [Medication administration](/home/ikechukwu/superstore-health-suite/backend/app/api/hospital.py:575) | References undefined `thread_id` **after committing** the record; the client receives a failure despite a successful write, inviting duplicate retries. |
| [Edge supplier-invoice posting](/home/ikechukwu/superstore-health-suite/backend/app/services/edge.py:270) | Calls unimported `has_permission`; affected replication commands cannot complete. |
| [Employee compensation](/home/ikechukwu/superstore-health-suite/backend/app/services/payroll.py:146) | Supplies `employee_id` both explicitly and in `**payload`; creating a compensation record raises `TypeError`. |

Repair each path and exercise it through a real endpoint/service transaction. Require a minimal Python lint gate for undefined names and duplicate keywords; `compileall` does not catch these failures.

**10 — High: supplied deployment health checks can prevent startup. Configuration finding.**

The [production API probe](/home/ikechukwu/superstore-health-suite/docker-compose.production.yml:51) requests `localhost`, but the [example allowlist](/home/ikechukwu/superstore-health-suite/.env.production.example:14) contains `app.example.com,api`. Trusted-host validation rejects that probe before readiness runs. Web and workers require the API to be healthy.

In the [store-node configuration](/home/ikechukwu/superstore-health-suite/deploy/store-node/docker-compose.yml:23), API dependents require `service_healthy`, but the API service and repository backend Dockerfile provide no health check. A custom image could supply one; the repository's default build does not.

Make probe hosts match the allowlist, add the missing store-node API check, and test complete Compose startup from clean images. No full Compose deployment was attempted during this audit.

**11 — High: production proxy paths and refresh-cookie paths do not match. Configuration finding.**

The web image uses `/edge-api`, while [`refresh_cookie_path`](/home/ikechukwu/superstore-health-suite/backend/app/core/config.py:20) defaults to `/api/v1/auth`. Neither production nor store-node Compose passes a corrected `REFRESH_COOKIE_PATH` to the API. Browser requests to `/edge-api/api/v1/auth/refresh` therefore do not match the cookie path. Cookie path matching is documented by [MDN](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie).

Login may appear successful because it returns an access token, but cookie-based refresh and logout revocation fail when the browser omits the cookie. Explicitly configure `/edge-api/api/v1/auth` for this topology and verify login, reload, refresh, and logout through the public web origin. Store nodes served over plain LAN HTTP additionally need an explicit transport/cookie design because `ENVIRONMENT=production` defaults to Secure cookies.

**12 — High: fresh database migration replay is broken. Reproduced.**

[`0001_baseline`](/home/ikechukwu/superstore-health-suite/backend/alembic/versions/0001_baseline.py:15) creates the **current** model metadata. Later historical migrations add columns already created by that baseline. On a new PostgreSQL database, `alembic upgrade head` failed in `0015_product_barcodes` with duplicate `products.barcode`.

[`db/bootstrap.py`](/home/ikechukwu/superstore-health-suite/backend/app/db/bootstrap.py:1) explicitly acknowledges this and creates/stamps fresh databases as a workaround. However, README deployment instructions and CI still replay the broken migration chain. Stamping current metadata also needs scrutiny for migration-only constraints, indexes, and data transformations.

Choose and document a reproducible schema baseline, and test both clean installation and upgrades from a representative deployed revision. Do not simply stamp an existing database to conceal unapplied changes. Downgrade/upgrade validation could not proceed after the initial failure.

**13 — High: signing out silently deletes unsubmitted offline work. Source-traced.**

The [dashboard logout handler](/home/ikechukwu/superstore-health-suite/frontend/src/components/dashboard-shell.tsx:274) always requests `purgeData: true`, including after network failure. [`clearOfflineData`](/home/ikechukwu/superstore-health-suite/frontend/src/offlineQueue.ts:229) clears the complete commands and snapshots stores, across owners. No pending-work check or synchronization warning exists in that handler, despite the queue comment saying staff are warned. Directly visiting the tenant logout page also purges.

An offline sale can be lost at shift change, and signing out one tab can erase another owner's retained work. Design a deliberate pending-work sign-out flow, scope removal to the relevant owner, and preserve recoverable queued mutations securely until synchronization or explicit disposal. Exercise this in a browser with an actual pending sale.

**14 — Medium: the backend dependency bound forces a vulnerable release family. Manifest scan confirmed.**

[`requirements.txt`](/home/ikechukwu/superstore-health-suite/backend/requirements.txt:20) requires `cryptography>=42,<44`; the audit resolved 43.0.3 and reported advisories for it and transitive `ecdsa` 0.19.2. There were nine returned records but seven distinct advisory IDs. See [deduplicated results](python-advisories.json).

For example, the upstream [bundled OpenSSL advisory](https://github.com/pyca/cryptography/security/advisories/GHSA-79v4-65xg-pq4g) specifies a 44.0.1 fix, excluded by the manifest. A later [name-constraint advisory](https://github.com/pyca/cryptography/security/advisories/GHSA-m959-cc7f-wv43) specifies 46.0.6. Upgrade to a tested maintained release that clears the complete current scan, then lock resolved backend dependencies. Evaluate actual reachability: the application defaults to HS256, so the [ECDSA timing advisory](https://github.com/tlsfuzzer/python-ecdsa/security/advisories/GHSA-wj6h-64fc-37mp) alone does not establish an exploitable application signing path. This audit did not exploit library vulnerabilities.

**15 — Medium: clinical privacy and mutation audit coverage is inconsistent. Source-traced.**

The combined patient-record endpoint records a purpose and access event, but [patient-document listing](/home/ikechukwu/superstore-health-suite/backend/app/api/clinical.py:106) returns document URLs and notes with neither. It also omits the task-queue-only role restriction used by the combined record endpoint. Built-in laboratory/radiology roles have `hospital.patients.read`, making this a materially different access path. Other clinical lists, such as emergency visits, similarly lack the dedicated access event.

[Contact/document/insurance mutations](/home/ikechukwu/superstore-health-suite/backend/app/api/clinical.py:77) commit directly without calling `audit`. This contradicts the documented promise that every business mutation is audited. Centralize clinical access policy and enforce an audited transaction boundary; verify coverage by executing representative reads and writes, not just checking route existence.

**16 — Medium: retention pruning fails against the audit outbox foreign key. Reproduced on PostgreSQL.**

[`maintenance.prune_events`](/home/ikechukwu/superstore-health-suite/backend/app/workers/maintenance.py:23) deletes audit events first, but [`SyncOutbox.event_id`](/home/ikechukwu/superstore-health-suite/backend/app/models/sync.py:42) references them without cascading deletion. Deleting an event created by `audit()` produced a foreign-key violation. When eligible retained events exist, the maintenance transaction fails before completing the other tables.

Define how retention interacts with synchronization history and client cursors, then archive/prune dependent records safely. Test an aged event with its outbox record and verify the whole maintenance transaction. Backup verification has a related operational mismatch: `backup_postgres.sh` produces `.dump.gpg`, but `verify_backup.sh` passes that encrypted file straight to `pg_restore --list` without decryption. A real restore drill remains outstanding.

**17 — Medium: access tokens are stored persistently but restored from a different store. Reproduced with the actual transpiled frontend module.**

[`saveTokens`](/home/ikechukwu/superstore-health-suite/frontend/src/auth.ts:46) writes through `storage()`, which returns `localStorage`. [`accessToken`](/home/ikechukwu/superstore-health-suite/frontend/src/auth.ts:124) reads from `sessionStorage`. After module/page reload, the reproduction found the token still in localStorage while `accessToken()` returned null.

This contradicts the documented memory-only behavior, retains a script-readable bearer token across browser sessions, and prevents offline ownership recovery after reload without a successful refresh. Choose an explicit session/offline model and implement it consistently. Browser reload, new tab, offline reload, session expiry, and logout need automated coverage.

**18 — Medium: password reset and email verification claim delivery without queuing it. Source-traced.**

[`request_password_reset`](/home/ikechukwu/superstore-health-suite/backend/app/api/auth.py:598) and [`request_email_verification`](/home/ikechukwu/superstore-health-suite/backend/app/api/auth.py:638) create hashed token records and return “instructions were queued.” [`issue_security_token`](/home/ikechukwu/superstore-health-suite/backend/app/services/security.py:25) does not create a communication job. With development token exposure disabled, the raw token is discarded without a delivery path.

Users cannot complete these self-service flows even if SMTP/SendGrid settings exist. Enqueue a delivery transactionally, keep responses non-enumerating, and verify successful delivery plus token consumption in staging. Production configuration should also reject enabling development token exposure.

**19 — Medium: CI and test coverage miss the failures above. Configuration and execution confirmed.**

The [backend CI job](/home/ikechukwu/superstore-health-suite/.github/workflows/verify.yml:24) installs `requirements.txt` then runs pytest, although pytest and pytest-asyncio are declared only in `requirements-dev.txt`. A clean environment is not guaranteed to contain them. CI does not enable `RUN_POSTGRES_TESTS=1`; its separate PostgreSQL job runs migrations only. Python runtime lint is absent, and the frontend lint gate currently fails.

Install the declared test dependencies, use a disposable PostgreSQL service for mandatory integration/concurrency tests, add the minimal runtime lint checks, and repair frontend lint. Add browser tests for login/refresh, checkout/offline retry, shift logout, dispensing, and partial payments. The positive default suite result should be reported together with the failed opt-in database test, not as a production-readiness signal.

**20 — Medium: the development tenant-creation endpoint remains public in production. Source-traced.**

[`POST /catalog/tenants`](/home/ikechukwu/superstore-health-suite/backend/app/api/catalog.py:76) has no authentication dependency or environment restriction. It creates a tenant, settings, and default roles without the controlled signup or licensed company-creation flow. The README says this legacy endpoint should be disabled in production, but no such guard exists.

An unauthenticated caller can create orphan tenants and consume namespace/database resources. Disable this path outside explicit local development or remove it in favor of controlled provisioning. Test the production-mode route boundary.

**What is working well**

The system has server-side permission evaluation with deny precedence, tenant filtering in many services, active membership checks, encrypted MFA/tenant secrets, refresh-session revocation and rotation, transactional audit/outbox writes in core services, and explicit conflict/dead-letter states. Several POS paths already lock inventory rows, and payment webhooks validate signatures and expected amounts. The service worker deliberately avoids caching API responses, and offline records carry tenant/user ownership. Type checking and production compilation pass, and the existing behavioral tests cover meaningful transaction cases.

These are useful foundations to preserve. The main weakness is inconsistent enforcement between routes and shared services: one endpoint applies a guard, while a sync, edge, or alternative clinical path omits it. Similarly, stock and accounting invariants are implemented differently across callers.

**Recommended repair order and acceptance evidence**

1. Close platform privilege escalation and audit existing role assignments. Acceptance: owner and custom-role users cannot reach any platform action or acquire cross-tenant membership.
2. Fix dispensing and stock invariants. Acceptance: no expired allocation, no excess dispensing, quantity conservation across transfers, and concurrent balance/movement equality on PostgreSQL.
3. Repair sync authorization/cursors, partial payments, and the four runtime failures. Acceptance: matching direct/offline authorization, complete cursor replay, and invoice/subledger/journal reconciliation.
4. Make deployment reproducible: migration baseline, health checks, proxy cookie paths, and dependency locks. Acceptance: clean startup, upgrade rehearsal, and login/refresh/logout through the deployed web origin.
5. Complete privacy, retention, recovery delivery, and offline sign-out behavior; make their tests mandatory. Acceptance: traceable clinical reads/writes, safe retention, a successful backup restore, delivered recovery links, and no silent loss of queued sales.

Favor targeted invariant and endpoint tests over adding more route-presence tests. Longer-term maintainability would improve by moving orchestration out of the large route modules, reusing validated commands across online/offline paths, and introducing bounded p
agination on broad clinical lists. Those structural changes should follow the immediate correctness repairs.

**Evidence files**

| File | Purpose |
| --- | --- |
| [application-reproductions.log](application-reproductions.log) | Synthetic HTTP results and stock/dispense/payment observations |
| [reproduce_application_findings.py](reproduce_application_findings.py) | Standalone in-memory reproduction; assertions describe the defects observed today |
| [postgres-reproductions.json](postgres-reproductions.json) | Concurrent stock, retention, and cursor results |
| [reproduce_postgres_findings.py](reproduce_postgres_findings.py) | Reproduction against the explicit disposable `audit_checks` database/socket |
| [backend-tests.log](backend-tests.log) | Default suite result |
| [postgres-tests.log](postgres-tests.log) | Existing integration-test failure and traceback |
| [postgres-migration.log](postgres-migration.log) | Fresh PostgreSQL migration failure |
| [python-advisories.json](python-advisories.json) | Deduplicated manifest advisory IDs and reported fixes |
| [npm-audit.json](npm-audit.json) | Frontend production dependency scan |

The reproduction scripts are audit evidence, not passing regression tests to add unchanged to CI. The PostgreSQL script expects the temporary instance/database identified in its connection URL; that instance is stopped. Recreate an isolated database or deliberately change that URL before rerunning it. Never point the repository's PostgreSQL test fixture at a real database: it drops application tables during teardown.


 The remaining work is mostly assurance and broader coverage:

  1. Generate hash-locked Python dependencies. The manifest is
     hardened, but requirements.lock still needs creation in an
     environment with reliable package-index access.

  2. Complete clinical privacy coverage. Documents, contacts,
     insurance, and emergency lists are fixed; other patient-detail
     routes still need the same purpose-bound access-event policy.

  3. Run real deployment verification. Start the production and store-
     node Compose stacks from clean images; verify login, refresh,
     logout, health checks, and migration startup through the public
     proxy path.

  4. Run a real restore drill. The encrypted backup verifier is fixed,
     but an isolated PostgreSQL restore from an encrypted backup still
     needs execution and evidence.

  5. Run PostgreSQL concurrency regression coverage in CI. Inventory
     and sync protections need repeated PostgreSQL stress runs, beyond
     the focused tests already run.

  6. Operational cleanup before production. Review existing tenant-
     local platform_* roles, revoke any untrusted assignments, rotate
     JWT and encryption keys, and investigate/correct historic
  clinical privacy policy across the remaining patient-data routes,
  then the dependency lock and deployment/restore rehearsals.