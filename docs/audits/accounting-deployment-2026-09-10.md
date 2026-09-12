# Accounting backend deployment — 2026-09-10

## Scope and outcome

With explicit approval for the pending migrations and forced sign-out, rebuilt
and recreated the API, sync, communications, and maintenance worker containers.
PostgreSQL and Redis were not restarted and their volumes were preserved.

The previous API image did not register `/api/v1/accounting/controls`. The new
API registers it in OpenAPI and returns HTTP 401 (authentication required), not
404, when called directly without credentials. Authenticated browser behavior
could not be verified because the public tunnel is blocked as described below.

## Migration safeguards

- Encrypted backups were captured before deployment and again after stopping
  application writers. Final backup:
  `backups/pre-accounting-20260910/superstore_20260910T122126Z.dump.gpg`.
- Verified full decryption and archive parsing using `pg_restore --file=/dev/null`;
  this did not restore data or write plaintext to disk. This is an integrity
  check, not a restore drill.
- Fixed Alembic's existing-database path to end the transaction automatically
  opened by schema inspection before Alembic owns the migration transaction.
  Added a regression test that checks persisted upgrades and repeatability.
- Applied revisions 0101–0103 from `0100_product_category_register`; a separate
  connection and the restarted API both confirmed
  `0103_security_email_deliveries (head)`.
- All 163 previously non-revoked sessions were revoked by the approved security
  migration. Users must sign in again.
- HTTPS password-reset and email-verification URLs were configured for the
  existing Vercel frontend pages. No secrets were added to tracked files.

Counts immediately before and after migration were unchanged: 20 journal
entries, 50 journal lines, 1 payable, 3 receivables, and 35,211 products. These
aggregate checks are not a row-by-row data reconciliation.

## Runtime checks

- Migration and accounting regression tests: 32 passed. The initial sandboxed
  asynchronous test run stalled; the bounded, approved outside-sandbox rerun
  completed successfully.
- API readiness: HTTP 200, database OK, Redis OK.
- Accounting controls: HTTP 401 with the normal authentication-required JSON.
- OpenAPI: `/api/v1/accounting/controls` present.
- All three worker containers running; observed sync and maintenance startup.
- Maintenance startup reported zero deleted records across its retention jobs.

## Remaining public-access blocker

At 12:22 UTC, the exact failing public URL
`https://super-store-ui-v1.vercel.app/edge-api/api/v1/accounting/controls`
returned HTTP 403 from ngrok, with `ERR_NGROK_727` and an explicit message that
the account's monthly HTTP request allowance was exhausted. This request did
not reach the updated API. The local route fix is verified; public end-to-end
verification remains blocked until tunnel service is restored or the upstream
is changed with owner approval. No ngrok billing, tunnel, or Vercel settings
were changed during deployment.
