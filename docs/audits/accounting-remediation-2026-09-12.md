# Accounting remediation — 12 September 2026

## UI coverage pass

An explicit audit of frontend coverage for every backend change, followed by
wiring where a workspace surface existed:

| Backend change | UI surface | Outcome |
| --- | --- | --- |
| M8 tax-register rule | POS checkout already offered **only approved rates** via a select, and the Expenses & taxes workspace creates rates (`/store/taxes`) | No gap — UI was ahead of the old backend validation |
| H1/H2 refund routing | Returns workspace posts `refund_method` and shows the server-computed total | Helper text added: refunds return what the customer paid (discount + VAT share); credit-tender balances credit the customer's account instead of paying the till twice. Errors surface in the page banner |
| M9 budget approval split | BudgetPanel `canApprove` capability | Wired in the quick-wins pass |
| M5 payroll reversal + remittance ordering | Payroll register | **Reverse** action on posted runs (`payroll.post`, reason prompt); remittance **Pay** button now hidden until the run is paid (previously clicked into the new server-side refusal) |
| M6 clinical/pharmacy invoice voids | Hospital billing table; Pharmacy invoice table | **Void** action on unpaid, non-voided invoices with reason prompt; voided rows reflect status |
| H3 claim write-off | Pharmacy claims queue | **Write off** action on rejected/paid claims (amount defaults to the unsettled balance), cumulative total shown in the notice |
| M11 account activate/deactivate | Accounting "Chart & periods" table | **Deactivate/Activate** row action (`accounting.manage`), hidden for system accounts; `is_system` added to the workspace `Account` type |
| M4 wallet 2310, M10 statement continuity, L1 dates, L2 limits, L3/L4 ledger hygiene | Accounting-level | No UI change required; the statement modal already shows in-dialog errors, so the new continuity refusal reads clearly |

Verification: `eslint src/app/accounting` clean; `tsc --noEmit` clean for every
touched file. Five pre-existing `react-hooks` lint errors remain in
`hospital/page.tsx` and `returns/page.tsx` (inline-component and effect
patterns that predate this work — those pages had never been linted); they are
unrelated to the added actions and left for a dedicated cleanup. The browser
harness was not re-run (its /tmp dependencies are environment-local); the new
actions follow the same permission-gated, server-confirmed patterns the
harness already covers.

### Deploy blocker follow-up

The two TypeScript errors in `src/app/security/page.tsx` (from the earlier
clinical-access work stream) blocked `npm run build` on deploy and were fixed:
`ClinicalAccessEvent` now matches the real backend response
(`fields_accessed` is nullable JSON **text**, not an array — the page also had
a latent runtime crash calling `.join` on it), and clinical events are adapted
into `AuditPresentation` (entity = the patient record) before reaching the
shared `auditSummary`/`auditWhen` helpers. Full `npm run build` passes.

## Scope

Implements the approved repair order from
`accounting-module-analysis-2026-09-12.md` in three passes: the six High
findings, the ledger-integrity Mediums (M1–M3), the quick-wins (M8, M9, M11,
M12), and the final pass (M4–M7, M10, the Low/Info items, and the PostgreSQL
concurrency gate). Nothing was deployed and no production data was touched.

## Final pass — findings and changes

| Finding | Remediation | Status |
| --- | --- | --- |
| M4: net salary payable and patient wallet balances commingled in account 2300 | Wallet postings (credit, refund, and invoice payment from wallet) now use a new protected **2310 "Patient wallet liability"**; migration `0106` creates the account for every workspace that has a 2300. Historical 2300 balances are deliberately **not rewritten** (repo policy: no history rewrites); an accountant may reclass via a reviewed journal in an open period | Fixed (forward) |
| M5: no payroll-run reversal; statutory remittances payable before salaries were disbursed | New `reverse_payroll_run` (also `POST /payroll/runs/{id}/reverse`, `payroll.post`): mirrored reversal journal with reversal linkage into the current open period, deducted loan installments restored to `due` with loan balances rebuilt (validated before mutation), unpaid remittances cancelled, run → `reversed`. Paid runs are refused. `pay_payroll_remittance` now requires the run to be **paid** first | Fixed |
| M6: only appointment billing could be reversed | `void_clinical_invoice` (covers lab, radiology, and generic via `POST /hospital/billing/invoices/{id}/void`) and `void_pharmacy_invoice` (`POST /clinical/pharmacy/invoices/{id}/void`): unpaid-only, mirrored reversal journal via the AR document's source-journal link, document voided, audited. Pharmacy voids are blocked while a claim is live (submitted/approved) so settlement cannot chase a void document. Stock is a dispense-workflow concern and is untouched | Fixed |
| M7: auto-created tender accounts ignored `active` and accepted manual journals | `tender_account` and the expense payment map now deactivate-check before every use, and create 1010/1020/1030/2200 clearing accounts as system/protected. Plain cash 1000 stays manually postable: opening balances have no other posting path (documented decision) | Fixed (with documented exception) |
| M10: bank statements had no continuity; reversed journals stayed matchable | New `validate_statement_continuity`: a statement's opening must equal the previous statement's closing for that account (first statement accepted). Matching eligibility (`auto_match`, `confirm_match`, and therefore reconcile revalidation) now excludes reversed journals | Fixed |
| L1: server-local default dates drifted from tenant business dates | New `tenant_today` helper mirrors the ORM hook's timezone logic; manual journals, journal reversals, payroll reversals, and the appointment-void reversal all use the tenant timezone (the appointment void now lets the hook stamp the date) | Fixed |
| L2: dashboard loaded every document/journal into Python | Dashboard aggregates in SQL; `limit` query parameters (1–1000, default all for compatibility) added to the journals/payables/receivables lists for clients that opt in | Fixed |
| L3: manual document journals lacked an approver stamp | Recognition journals stamp `approved_by` | Fixed |
| L4: manual journal references could be reused | Partial unique index `uq_manual_journal_reference` (manual journals only — operational journals legitimately repeat references, e.g. several receipts per order); model + migration `0107` | Fixed |
| L6: voids/refunds ignore bank-reconciliation state | **Not changed, by design**: refunding a reconciled card payment is normal business; the reversal journal is a new movement the next statement matches. Blanket blocks would break legitimate refunds | Documented, no change |
| L7–L12 (frontend/informational) | Journal editor rejects malformed amounts with an honest message and no longer sends the dead `requires_approval` field (L7, plus Info-10); success notice clears on tab change (L8); `isAmount` verified correct as-is — integers already pass the regex, no change (L9); reversal dialog states who raised the journal (L10); integrity panel remount key includes pending/unposted counts so approval refreshes it (L11); CSV opening rows carry the day-before-from date (L12) | Fixed |

## PostgreSQL concurrency validation (sign-off gate)

New `tests/test_accounting_postgres.py` (schema-isolated, fails closed without
`RUN_POSTGRES_TESTS=1` + an explicit `TEST_DATABASE_URL`), run against a
disposable PostgreSQL 16 container during this pass:

- **Concurrent PO receipts**: two simultaneous receipts of the same
  outstanding quantity serialize on the order row lock — exactly one posts,
  the other fails over-receipt, payable lands at 6.00.
- **Concurrent payable settlements**: two simultaneous 70.00 settlements of a
  100.00 document serialize on the document lock — one succeeds, the other is
  rejected on the reduced balance; `paid_amount` = 70.00.
- **Migrations**: the full Alembic chain 0001 → 0107 applies cleanly on
  PostgreSQL; `ix_journal_lines_account_id` and `uq_manual_journal_reference`
  verified in the catalog afterwards.

## Findings and changes (earlier passes)

| Finding | Remediation | Status |
| --- | --- | --- |
| H1: POS refunds ignored VAT and the sale's discount share; taxed/discounted sales could never reach `refunded` | Refunds now allocate each returned line's proportional discount share and VAT (`money()` throughout); the refund journal posts Dr 4000 net / Dr 2205 VAT / Cr total; the final return of a sale absorbs the cumulative rounding residual so total refunds equal what the customer paid to the cent; `SaleReturn.total` is now net+tax so the `partially_refunded` → `refunded` flip works | Fixed |
| H2: refunds of credit-tendered sales paid cash while the receivable stayed open | Refund destinations are allocated paid-portion-first: the requested tender (cash/card/bank/credit note) is paid only from the sale's non-credit payments less prior tender refunds, and the remainder credits 1100 and depletes the sale's open receivable documents (credit-note-against-invoice semantics; `voided` when fully credit-noted, `paid` when payments cover the reduced amount). Cash-like refund methods with no paid balance remaining are rejected with an actionable error | Fixed |
| H2 (mirror): `void_sale_return` reversed gross totals and would not balance the new refund journals | Voids recompute the return's net/tax allocation and reverse the exact tender/AR split read from the original journal; receivable documents depleted by the voided return are re-opened (most recently depleted first) with status recomputed from balances. Returns posted before this change still reverse exactly as originally posted | Fixed |
| H1 (adjacent): a fully discounted sale could not even be posted — the sale journal contained 0/0 tender and revenue lines violating the one-sided CHECK | `create_sale` skips zero-amount tender lines, zero-value credit receivables, and a zero taxable revenue line | Fixed |
| H3: non-pharmacy insurance claim settlements posted nothing; the insurer's money never entered the ledger | The `paid` transition posts Dr 1020 HMO remittance clearing / Cr 1100 patient receivables (`insurance_claim_settlement`, claim as source) whenever no pharmacy invoice is linked; the pharmacy-invoice path is unchanged. New permission-gated write-off: `POST /clinical/insurance-claims/{id}/write-off` posts Dr 5900 insurance claim write-offs / Cr 1100, capped at the uncollected balance (claim amount − settlements − prior write-offs), reason required, audited | Fixed |
| H4: zero-cost stock write-offs posted a 0/0 journal, failed the DB CHECK, and rolled back opaquely | The write-off journal is only posted when the written-off value is positive; the movement, batch depletion, and audit event are unchanged | Fixed |
| H5: bulk opening-stock import posted a journal with a fabricated `reference_id`, no expiry validation, and unlocked balance mutation | The import now lives in the service layer (`receive_opening_stock`): a shared import id links the journal to every movement in both directions via existing reference columns, expired rows are rejected, balances/batches are locked, amounts are quantized before pricing, and duplicate source references are rejected. The API endpoint is a thin call | Fixed |
| H6: the default `accountant` role could not read trial balance, financial statements, budget variance, or the aged ledger | `accountant` now grants `reports.read`; existing tenants pick the grant up automatically when default roles are re-seeded | Fixed |
| M1: concurrent PO receipts could over-receive; manual receipts had no duplicate protection | `receive_purchase_order` locks the order row (`with_for_update`) so the outstanding-quantity check cannot be raced; `receive_stock` rejects a repeated `(receipt type, source reference + reason)` receipt | Fixed |
| M2: PO receipt totals were unquantized and relied on database column rounding | `received_total` accumulates `money()`-quantized line values; journal, payable, and movement cost always agree to the cent in every dialect | Fixed |
| M3: net-zero stock counts posted nothing while composition changed; surplus was credited to "expired and damaged stock expense"; expected counts read without a lock | Shortage and surplus are tracked and posted separately (a mixed count posts both directions); the expected read uses the locked balance helper; account 5300's default name is now "Inventory adjustments" | Fixed |
| M8: an empty tax register let a client charge any VAT rate | A nonzero `tax_rate` now requires the tenant to have an approved rate in the tax register; the untaxed path is unchanged. (This closes the documented legacy "declared-rate" behaviour; tenants must configure rates before charging tax) | Fixed |
| M9: the budget creator could approve their own budget | Budget approval now requires `accounting.approve` (drafting stays `accounting.manage`), mirroring the journal maker-checker; the accounting workspace shows the Approve button from the same capability. Residual note: a holder of both capabilities can still self-approve — the same accepted-risk class as journal reversals; budgets carry no `created_by` column, so creator independence cannot be enforced without a migration | Fixed (permission split) |
| M11: accounts could never be deactivated — the `active` flag was checked everywhere but set nowhere | `POST /accounting/accounts/{id}/deactivate` and `.../activate` under `accounting.manage`, with row locks, audited state changes, 409 on redundant transitions, and a hard block on system/protected control accounts (the ledger relies on them). Pending journals referencing a deactivated account already fail approval with a clear error | Fixed |
| M12: `journal_lines.account_id` was unindexed; every ledger report join/filter degrades on large ledgers | `index=True` on the model column plus migration `0105_journal_line_account_index` (idempotent, SQLite-safe) | Fixed |

## Behaviour and compatibility notes

- **Final-pass additions**: patient wallet postings move to account 2310 —
  tenants with wallet history keep it in 2300 until a reviewed reclass;
  payroll runs gain a `reversed` state and statutory remittances can no longer
  be paid before the run; clinical/pharmacy invoice voids are unpaid-only and
  (pharmacy) blocked while a claim is live; bank statements must chain from
  the previous closing balance and reversed journals can no longer be matched;
  sale tax requires a configured register (M8 note below still applies). The
  void endpoints execute on the main backend only — store-node (edge) enqueue
  support is future work, consistent with the write-off endpoint.
- **Quick-wins pass additions**: budgets approve under `accounting.approve`
  (custom roles granting only `accounting.manage` lose budget approval until
  they also grant the approve capability); tax charging requires a configured
  tax register; the accounting workspace's budget Approve button follows the
  new capability. Migration `0105` must run with the coordinated backend
  release (additive index only — safe on a live ledger, takes a brief lock).
- **Credit-sale refunds route differently.** Refund payouts are capped at the
  sale's non-credit payments. A credit sale refunded as `credit_note` relieves
  the receivable instead of creating a 2200 store-credit liability when no
  paid balance remains; cash/card/bank refunds of a sale whose paid balance is
  exhausted are rejected with "refund the remaining credit balance as a credit
  note". POS clients need no contract change, but staff should expect the
  destination (till vs customer account) to follow the original tender.
- **Receivable documents are reduced by refunds** (credit-note-against-invoice
  semantics). `Receivable.amount` is no longer strictly immutable for
  POS credit sales; settlement logic treats the reduced amount as outstanding.
- **Claim settlements without a linked pharmacy invoice relieve the AR control
  without a document.** This is deliberate: the money must hit the ledger. The
  ledger-controls panel (`unlinked_open_documents`, AP/AR reconciliation
  differences) is the detective control for resulting drift, and the new
  write-off is the correction path.
- **`SaleReturn.total` now includes tax and the discount share.** Sales that
  were partially refunded *before* this release carry legacy gross totals;
  their status transitions may complete slightly early or late (within the
  old rounding), and voiding those legacy returns still reverses exactly what
  was originally posted (legacy-format detection is automatic).
- **Account 5300's default name changed to "Inventory adjustments"** for new
  tenants; existing rows keep the old name (`account()` never renames) — a
  cosmetic rename can be done directly in the workspace if desired.
- **`stock.bulk_received` audit events now use the import id** as the record
  id (previously the constant "bulk-opening-stock") and include the journal id.
- **Bulk import validation errors return HTTP 400** (service `ValueError`s via
  the global handler) instead of the previous inline 422s; messages are unchanged.
- Not fixed here (noted in the analysis): voiding a sale with a
  partially-paid receivable leaves that document dangling — same class as the
  M4–M12 items still open.

## Verification

- Full backend regression suite: **192 passed, 9 skipped** (up from 166 passed
  / 7 skipped before this pass; the 9 skips are the PostgreSQL-gated
  integration checks, of which the two new concurrency tests were run
  separately against a real PostgreSQL 16 and passed — see above).
- New regression coverage: `tests/test_pos_refund_accounting.py` (9 scenarios:
  taxed+discounted full refund, repeated partial returns with residual,
  credit-note refund + void restoring the receivable, credit-sale cash refund
  rejection, full credit-note refund voiding the document, mixed-payment
  routing, credit-note-then-cash tender capacity, zero-total refund without
  CHECK violation, untaxed refund with voided-return split exclusion),
  `tests/test_stock_integrity_controls.py` (zero-cost write-off, bulk import
  linkage/expiry/dedupe/quantization, manual-receipt dedupe, fractional-PO
  receipt quantization), `tests/test_stock_count_accounting.py` (offsetting
  shortage/surplus posts both directions), `tests/test_tenant_payment_and_hmo.py`
  (claim settlement posting, write-off headroom), `tests/test_accounting_controls.py`
  (accountant report access).
- The pre-existing refund/write-off, stock-count, clinical-accounting, and
  accounting-controls suites pass unchanged except where the new sign
  convention and allocation required the documented updates above.
- Python syntax/undefined-import checks pass on all changed files.

Reproducible command:

```sh
cd backend
ENVIRONMENT=test DATABASE_URL=sqlite+aiosqlite:///:memory: venv/bin/python -m pytest -q

# PostgreSQL concurrency + migration checks (disposable container):
docker run -d --rm --name acct-pg -e POSTGRES_PASSWORD=test \
  -e POSTGRES_DB=test_accounting -p 127.0.0.1:55433:5432 postgres:16
RUN_POSTGRES_TESTS=1 \
TEST_DATABASE_URL=postgresql+asyncpg://postgres:test@127.0.0.1:55433/test_accounting \
  venv/bin/python -m pytest tests/test_accounting_postgres.py -q
DATABASE_URL=postgresql+asyncpg://postgres:test@127.0.0.1:55433/test_accounting \
  venv/bin/alembic upgrade head
docker stop acct-pg
```

## Still open

All 18 High/Medium findings are closed. What remains is outside code:

- **Business decisions for the accountant**: tax register configuration (the
  tax-bearing expense workflow stays blocked until input-tax policy is
  reviewed), optional reclassification of historical 2300 balances into 2310,
  and review of the actual books on a staging copy (the integrity panel's
  undated-journal, unlinked-document, and AP/AR control exceptions).
- **Capability work by scope decision only** (not defects): multi-bank
  configurability, FX revaluation, fixed-asset register, department
  dimensions, server-side pagination of the deep report routes, historical
  aging reconstruction, and a classified IAS 7 cash-flow statement.
- **Migration 0106's insert path** ran on PostgreSQL within `upgrade head`
  but had no 2300-bearing tenant in the fresh database; it is exercised by
  design review rather than by data. Consider verifying it on a staging copy
  of production data before the coordinated release.
- Deploy as one coordinated backend/frontend release (migrations 0105–0107
  are additive; the wallet, budget-permission, and tax-register behaviour
  changes are client-visible).
