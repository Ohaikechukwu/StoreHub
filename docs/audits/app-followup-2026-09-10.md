# Application follow-up — 10 September 2026

Implemented the seven issues identified in the follow-up review. Changes are
in the backend workspace and the separate `frontend` repository. This work
does not deploy the application or change its production database.

| Issue | Result |
| --- | --- |
| Sync retries bypass current operation permissions | Initial submission, manual retry and conflict resolution share operation/branch validation. Worker execution reloads the original device owner's active user, tenant, membership, employee branch and current grants. Revoked access becomes a reviewable conflict. Audit events identify the original operator. |
| Clinical worklists omit access records | Medication and referral reads require a nonblank purpose and commit one access event per returned patient. Joined patients are tenant-filtered. The corresponding frontend requests identify their care workflow. |
| Dashboard omits partially paid balances | AP and AR exposure includes remaining amounts on open and partially paid documents. Paid documents and other tenants remain excluded. |
| POS advertises unsupported offline saving | Offline payment is disabled, misleading queue/cache paths are removed, and the browser no longer downloads a catalogue it cannot retain. An uncertain payment keeps its basket/request ID in memory; changing the payment while it is unresolved is blocked. Reloading with a basket triggers the browser's leave-page prompt. |
| Frontend runtime image includes source/dev dependencies and runs as root | Next standalone output is packaged with static/public assets and runs as the `node` user. Build context excludes `.env`, `.env.*`, Git metadata and key files. |
| Timestamp cursor can miss late commits | Migration 0104 adds tenant delivery positions. Each ORM publication atomically updates its tenant counter within the publishing transaction, holding the row lock until commit. Pulls use these positions rather than transaction-start timestamps or UUID ordering. |
| PostgreSQL tests can target/drop application tables | The fixture requires an explicitly named test database, creates a random private schema and removes only that schema. It no longer calls metadata `drop_all` against a shared database. |

## Compatibility and rollout

- Back up and coordinate backend/worker deployment with migration
  `0104_sync_delivery_order`. Stop old application writers before applying it;
  old binaries cannot supply the new mandatory outbox position. No production
  migration or restart was performed during this work.
- Existing timestamp/JSON cursors replay retained history once, then receive a
  version-2 cursor scoped to their tenant. Consumers should deduplicate using
  the unchanged event IDs. Replay does not recreate business transactions.
- Position allocation applies to ORM `SyncOutbox` insertions. Direct SQL or
  bulk import publishers must use the same transaction-held counter protocol;
  an ordinary PostgreSQL sequence does not guarantee commit ordering.
- Browser storage remains disabled. A basket/request can be recovered only
  while its page remains open; server-confirmed sales remain durable.
- Medication/referral API clients must send `purpose`. Updated frontend
  callers do so; older clients receive a validation error rather than an
  unaudited clinical response.

## Verification

- Focused backend regression suite: 39 passed.
- PostgreSQL 16 regression suite: 6 passed, including late commits, simultaneous
  publication, legacy cursor replay, tenant isolation and migration round trip.
  Tests ran in a separate temporary container with an in-memory data volume.
- Fresh PostgreSQL installation from baseline 0103 through migration 0104 passed.
- Final frontend Docker build passed, including TypeScript compilation.
  Runtime inspection confirmed UID 1000 and no application source directory,
  TypeScript installation or environment files in the image.
- Targeted frontend lint and Python undefined/unused-symbol checks passed.
- Browser regression harness: `frontend/scripts/app-followup-browser.mjs`.
  It intercepts every API request with synthetic data and targets localhost
  only. Results/screenshots are under `/tmp/superstore-app-followup-browser`.
- The first full backend run found two email tests inheriting this machine's
  configured frontend URLs. Their fixtures now explicitly configure test-only
  recovery URLs instead of depending on the environment.

Full backend rerun: **166 passed, 7 skipped** in 245.49 seconds. Six of the
skipped PostgreSQL checks passed separately against PostgreSQL 16; the other
pre-existing integration skip was not exercised. Two Alembic configuration
deprecation warnings remain. Log: `/tmp/superstore-followup-backend-tests.log`.

Browser checks passed with no runtime errors: offline payment blocking,
recovery using an identical request, rejection of changed payment details
during uncertainty, and required clinical purposes. Temporary PostgreSQL/web
containers and their private network were removed after verification. The
local image `superstore-followup-web:verify` remains available for review.

Broader production assurance from the earlier audits remains separate:
actual-books reconciliation and tax configuration, a real backup restore
drill, dependency locking, provider delivery and live user acceptance.
