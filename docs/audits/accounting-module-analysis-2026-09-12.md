# Accounting module analysis — 12 September 2026

## Scope and method

Full analysis of the Accounting module as it exists in the working tree today, following the
9 September remediation audit and the 10 September deployment/follow-up work:

- **Core module read line-by-line**: `app/services/accounting.py`, `accounting_reports.py`,
  `bank_reconciliation.py`, `app/api/accounting.py`, `app/models/accounting.py`,
  `accounting_controls.py`, `app/schemas/accounting.py`, `app/services/common.py`.
- **Cross-module ledger writers audited line-by-line**: POS/store (`pos.py`, `store.py`),
  purchasing/inventory (`purchasing.py`, `inventory.py`, `api/inventory.py`),
  payroll/clinical/hospital (`payroll.py`, `clinical.py`, `hospital.py`,
  `manual_clinical_payments.py`).
- **Frontend workspace**: all files under `frontend/src/app/accounting/` plus the shared
  api/authorization/dialog libraries and the browser harness.
- **Authorization model**: `core/authorization.py` role→capability grants affecting accounting.
- **Migrations** `0006`, `0040`, `0041`, `0043`, `0044` checked against the models.
- **Every High finding below was independently re-verified in source before reporting.**
- Full backend regression suite run during this analysis: **166 passed, 7 skipped**
  (isolated in-memory databases; matches the follow-up audit's rerun).

This is a code and isolated-test analysis. It is not an audit of the production books, a
statutory-compliance certification, or a deployment.

## Assessment

The core ledger engine is in materially good shape: exact Decimal money, balanced-by-construction
postings, a single ORM insertion hook that enforces fiscal-period and business-date control on
every operational writer (no raw-SQL journal writes were found anywhere), independent manual-journal
approval, protected control accounts, exact-match bank reconciliation with a finalisation control,
and honest reporting (opening-inclusive GL, cumulative balance sheet with unclosed earnings, no
fabricated cash-flow). Every remediation claimed in the 9 September audit is present and regression-tested.

The remaining risk is concentrated **outside** the core engine, in the operational subledgers that
feed it: POS refunds (VAT and receivables), insurance claims (no posting for non-pharmacy
settlements; patient-only AR), inventory import/write-off paths (an orphaned journal and a
constraint-violating zero-amount journal), and one authorization inconsistency that locks the
default accountant out of the primary financial reports.

## Findings

### High

**H1. POS refunds never reverse VAT, and refund amounts are pre-tax/pre-discount.**
`app/services/pos.py:380-425` — the `sale_return` journal is only Dr 4000 Revenue / Cr tender
(+ inventory/COGS when resellable). The original sale credited `tax_amount` to 2205 VAT payable
(`pos.py:871-873`) and the void path *does* reverse VAT (`pos.py:467-470`), so the omission on
refunds is inconsistent, not a policy. Refund totals are `qty × unit_price` with no share of
`sale.discount` and no tax (`pos.py:382`), while the customer originally paid the tax-inclusive,
discount-adjusted total (`pos.py:773-777`). Consequences: overstated output VAT; customers
under-refunded by the tax they paid; and the completeness test `total_returned >= sale.total`
(`pos.py:400-404`) can never be met for a taxed or discounted sale, so the sale is stuck at
`partially_refunded`.

**H2. Refunding a credit sale pays cash while the receivable stays open.**
`app/services/pos.py:407-420` — `refund_method` is independent of the original tender. A credit
sale debited 1100 and opened a `Receivable` (`pos.py:864-870`); a later refund credits cash/card
while the AR document remains open and collectible — the customer can be repaid *and* still owe.
Only `void_sale` voids receivables, and only while `status == "open"` (`pos.py:476-482`) — a
partially-paid receivable stays active while its cash-side journal is reversed.

**H3. Insurance claim settlement posts nothing for non-pharmacy claims.**
`app/services/clinical.py:334-341` — the `paid` transition looks only for a linked
`PharmacyInvoice` (and pays it through HMO clearing correctly). Claims without a pharmacy invoice
— lab, radiology, generic, or unlinked — record `settled_amount` on the claim with **no journal**:
insurer money never enters the ledger, and the patient AR raised for the full invoice is never
relieved. Related structural gap (same theme): the entire invoice is debited to patient
receivables 1100 (`hospital.py:755-768`, `895-908`, `965-981`; `clinical.py:404-418`) — there is
no insurer receivable dimension, and a rejected claim leaves the balance parked in patient AR
with no write-off/allowance posting path anywhere.

**H4. Zero-cost stock write-off posts a 0/0 journal and fails on a database CHECK.**
`app/services/inventory.py:296-317` — `amount = money(quantity × unit_cost or 0)`; zero-cost
batches are reachable (cost defaults to `product.cost_price`, which defaults to 0). Unlike
`receive_stock` (`if amount:`) and `post_stock_count` (`if variance_cost:`), the write-off journal
is created unconditionally → two lines with debit=0, credit=0 violate `ck_journal_line_one_sided`
(`models/accounting.py:49`) → IntegrityError surfaces as an opaque 409 and the whole write-off
rolls back. Zero-cost write-offs are impossible via the app.

**H5. Bulk opening-stock import posts a journal linked to nothing, outside service-layer controls.**
`app/api/inventory.py:178-245` — reimplements receiving inline instead of calling the service:
`JournalEntry(reference_type="bulk_opening_stock", reference_id=uuid.uuid4())` — a fabricated
random UUID matching no document; the `StockMovement` rows are not linked to the journal either.
Also: no expiry-date validation (unlike `receive_stock` and PO receipt), balance/batch rows
mutated without `with_for_update` (lost-update under concurrency), and `batch.unit_cost`
overwritten on every import. The Dr 1200 / Cr 3100 opening-clearing entry — exactly the account
scrutinised during opening-balance reconciliation — has no audit trail back to its source.

**H6. The default `accountant` role cannot read the primary financial reports.**
`core/authorization.py:134-135` — `accountant` grants `accounting.read/post` but not
`reports.read`. The trial-balance, financial-statements (`api/accounting.py:976`, `990`),
budget-variance (`api/accounting.py:205`), `/reports/accounting` and `/reports/accounting/aged`
(`api/reports.py:75`, `83`) endpoints all require `reports.read` → 403 for accountants. Meanwhile
`store_manager`/`pharmacy_manager` hold `reports.read` **and** `accounting.read`
(`authorization.py:168-177`) and can read everything. Either `accountant` should gain
`reports.read`, or the financial reports should gate on `accounting.read`.

### Medium

**M1. PO receipt has no order-row lock and no idempotency.**
`app/services/purchasing.py:521-623` — `order` fetched without `with_for_update()` (contrast the
rollback path at `:484`); the over-receipt check reads a snapshot, so concurrent receipts of the
same remaining quantity both pass and both post inventory+payable. No idempotency key on any
receiving path; `receive_stock` requires `source_reference` but never dedupes it
(`inventory.py:225-229`); the supplier-invoice-number duplicate check is skipped when the
reference is blank/auto-generated (`purchasing.py:32-47`, `190-192`).

**M2. `received_total` is unquantized at the posting boundary.**
`app/services/purchasing.py:579` — `received_total += quantity * line.unit_cost` (quantity is
arbitrary-precision Decimal) feeds journal lines and `Payable.amount` directly. PostgreSQL's
Numeric(14,2) rounds both sides identically so the entry stays balanced, but rounding is silent
DB behaviour rather than the money contract; on SQLite (tests) values stay 4-dp, so prod and test
disagree (e.g. a 13.965 payable rejects a 13.97 settlement in tests but not in prod).
`receive_stock` does it correctly (`inventory.py:245`).

**M3. Stock-count posting anomalies.**
`app/services/inventory.py:424-467` — (a) `variance_cost` is a net figure: offsetting shortages
and surpluses post no journal while per-product composition changes (asset total ties; subledger
trace lost); (b) surplus is credited to 5300 "Expired and damaged stock expense" — misleading
accounting for found stock; (c) `get_balance` (no lock) reads the expected quantity, unlike every
other mutation path (`_locked_balance`), so a concurrent sale between read and adjust corrupts
the recorded variance.

**M4. Account 2300 is double-booked: net salary payable and patient wallet liability.**
`payroll.py:28` ("Net salary payable") vs `hospital.py:1087`, `1160` ("Patient wallet liability")
— `account()` returns the existing row by code and validates only `account_type`, never the name
(`common.py:22-31`). Unpaid net salary and patient wallet balances commingle in one control
account; neither can be reconciled without joining transaction tables.

**M5. Payroll: no reversal of a posted run; remittances can outrun salaries.**
`payroll.py` — the lifecycle is terminal (draft→approved→posted→paid, `:325-:447`); the
`reversal_of_id` machinery used by hospital billing is never used by payroll, so a mis-posted run
is permanent in-system. `pay_payroll_remittance` (`:424-447`) requires only the remittance be
`due` — PAYE/pension can be remitted while the employees' net pay (sitting in 2300) is still
undisbursed.

**M6. Only appointment billing can be reversed.**
`hospital.py:432-450` (`cancel_appointment_billing`, proper mirrored reversal with linkage) is
the only reversal in clinical/hospital billing. Lab, radiology, pharmacy, and generic clinical
invoices have no void/reversal path — a mis-bill is permanent outside manual journals.

**M7. POS/auto-created accounts bypass the active and protection controls.**
`common.py:18-32` — `account()` neither filters nor checks `Account.active`, so sales keep
posting to a deactivated tender/revenue account (`pos.py:852-855`, `407-412`; only `create_expense`
checks active, `store.py:118-119`). Auto-created accounts default `allow_manual_posting=True`, and
codes 1000–1030 are **not** in `PROTECTED_CODES` (`services/accounting.py:29`), so manual journals
can post directly to cash/settlement accounts created through POS or expense routing — inconsistent
with the protected control-account policy applied to 1100/2000.

**M8. Arbitrary VAT rate accepted when the tax register is empty.**
`app/services/pos.py:766-772` — the payload rate is validated only `if approved_rates:`; a tenant
with no configured rates accepts any client-supplied rate, posting an arbitrary credit to 2205 on
every sale. (Documented as "legacy behavior" in a comment; combined with H1, VAT is the weakest
account in the ledger.)

**M9. Budget maker-checker is absent.**
`api/accounting.py:92-155` — create and approve are both `accounting.manage`; the creator can
approve their own budget, inconsistent with the independent-approval control on journals.
(Also: budget lines accept any account type, so an asset account can be "budgeted".)

**M10. Bank reconciliation: no continuity and no reversal awareness.**
`services/bank_reconciliation.py` — (a) `opening_balance` is never tied to the ledger balance or
the previous statement; a fabricated opening passes as long as internal arithmetic ties (this is
the known bank-to-book gap, still open); (b) journal eligibility for matching
(`:112-120`, `:66-79`) has no `reversed_by_id IS NULL` filter, so a reversed manual journal can
still be matched; (c) reversing a journal that a reconciled statement matched produces no warning
or unmatch.

**M11. Accounts cannot be deactivated.**
`Account.active` is checked across the module, but no API endpoint sets it to False — the API
surface is create + list only (`api/accounting.py:456-510`). A mistyped account is immortal from
the application.

**M12. Missing index on `journal_lines.account_id`.**
`models/accounting.py:44` — PostgreSQL does not auto-index FK columns; every
`account_totals`/general-ledger/bank-match query joins or filters on it. On a large ledger these
reports degrade badly. (`journal_entries.reference_id` and `ledger_settlements.journal_entry_id`
are also unindexed, lower impact.)

### Low / Informational

- **L1. Server-local dates on some paths**: manual journals default `date.today()`
  (`services/accounting.py:112`) and `cancel_appointment_billing` uses `date.today()`
  (`hospital.py:439`) instead of the tenant-timezone date the ORM hook derives; near midnight
  (Africa/Lagos vs UTC server) the date/period attribution can differ by a day.
- **L2. Unbounded result sets**: dashboard loads all payables/receivables/journals
  (`api/accounting.py:997-1034`); journals/payables/receivables/contacts/GL lists return full
  result sets. Known from the prior audit; still open; will hurt as the ledger grows.
- **L3. Manual document recognition journals auto-approve without an `approved_by` stamp**
  (`services/accounting.py:417-427`) — cosmetic inconsistency vs settlements, which stamp it.
- **L4. Manual journals accept duplicate `(reference_type, reference_id)`** — no uniqueness
  constraint; traceability-only concern.
- **L5. `PROTECTED_CODES` duplicated as a literal** in `api/accounting.py:475` — drift risk vs
  the service constant.
- **L6. POS voids/refunds ignore bank state**: no check whether the payment was matched to a
  reconciled statement before reversing the clearing account (`pos.py:440-485`; the rec engine
  has no reverse-awareness either) — a settled card payment can be silently reversed.
- **L7. Frontend, `cents()` silently returns 0 for >2-dp typed input**, producing a wrong
  validation message ("needs either a debit or credit") for an amount the user did enter
  (`accounting-ui.tsx:52-53`, `journal-editor.tsx:69-80,150-157`). No corruption possible — the
  value is never POSTed.
- **L8. Frontend, success notice persists across tabs** (`page.tsx:101,155-158,213-220`) — a
  settlement banner can be misread as applying to the newly selected view.
- **L9. Frontend, shape validation is uneven**: `ledger-controls`/`financial-reports` validate
  runtime shapes and 404s well (`response-contract.ts`), but journals/documents/bank/budget
  panels cast responses directly, and `isAmount` rejects integer-formatted strings
  (`response-contract.ts:8-10`) — a legacy backend emitting `"100"` would trigger the
  compatibility screen unnecessarily.
- **L10. Self-reversal is possible for a holder of both `accounting.post` and
  `accounting.approve`** (frontend `page.tsx:435-446`; backend `reverse_journal` has no
  creator check). Consistent with the prior audit's documented decision ("both permissions
  required"), but the reversal dialog does not surface who created the entry.
- **L11. Integrity-panel remount key is counts-based** (`page.tsx:574-585`) — approving a pending
  journal changes status but not counts, so the panel can show stale diagnostics until manual
  refresh.
- **L12. CSV opening-balance rows carry the activity start date** rather than "day before from"
  (`financial-reports.tsx:351-358`); the on-screen caption is accurate, the export is slightly
  misleading. CSV escaping/injection guards themselves are solid.

## What verified sound (fair-balance notes)

- Every posting site in every module is balanced by construction, Decimal-only, 2-dp; no float
  money anywhere; no raw-SQL journal writes anywhere (the ORM period hook is a complete guard for
  ORM writes — its known limit is non-ORM paths, of which H5's import is the one real instance).
- The ORM insertion hook (`accounting_controls.py`) is tenant-scoped, timezone-aware, locks the
  period row, rejects closed periods and period/date mismatches, and its ValueError converts to a
  clean HTTP 400 via the global handler; failed flushes roll back atomically through `get_db`'s
  session teardown.
- Manual-journal controls: always pending, independent approval with full revalidation under row
  locks, rejection with audited reason, manual-only reversals (source transactions must reverse
  through their workflow), later-period reversals for closed periods, protected-account blocks at
  both submit and approve.
- Settlements: document row locks make the per-document duplicate-reference check race-safe;
  settlement accounts restricted to active 1000–1030 assets; source-journal liveness verified.
- Payroll arithmetic is exact and balanced (gross = net + deductions; employer pension double-sided),
  PAYE brackets correct with reliefs and minimum-tax floor, maker-checker and duplicate-payment
  guards on every state transition.
- POS sales idempotency is production-grade (unique `client_request_id` + savepoint race handling);
  FEFO batch-exact COGS and anti-double-return batch accounting.
- Reports: opening-inclusive GL, net closing trial balance, cumulative balance sheet with unclosed
  earnings and explicit balance check, honest labelled cash-movement (no fabricated IAS 7 claim),
  one shared implementation behind both workspaces (parity tested).
- Frontend: exact bigint-cents arithmetic, double-submit locks everywhere, mixed-version response
  validation where it matters most, no XSS surface, accessibility checks in the harness.
- Tenant isolation is consistent across all audited files; the two known gaps are
  defense-in-depth only (`pos.py` session totals/movement lookups by bare UUID).

## Prior-audit remediation verification

All 24 remediation rows in `accounting-audit-2026-09-09.md` were checked in the current tree and
**each is present and regression-covered** (exact-money limits; account-type/reserved-code checks;
period hook; approval revalidation; rejection; manual-only and later-period reversals; document
linkage; settlement-account restriction; opening-inclusive GL/net trial balance; statement parity;
cash-flow honesty; exact bank matching + finalisation; budget signs/uniqueness; expense-tax block
on 2100 — confirmed airtight for its scope at `store.py:94-97`; expense tender routing; integrity
panel; aging disclosure; UI hardening; mobile a11y). The 9 September suite was 144 passed / 3
skipped; today it is **166 passed / 7 skipped**.

## Still-open scope gaps (documented, unchanged)

Tax configuration remains a release blocker for tax-bearing expenses; classified cash-flow
statement; statutory reporting layer (IFRS/IAS 1 completeness, comparatives, notes, year-end);
multi-bank configurability; FX revaluation; fixed-asset register; department dimensions; server-side
pagination; PostgreSQL concurrency validation (SQLite tests cannot prove the row-lock behaviour —
directly relevant to M1 and M3); historical aging reconstruction; direct-SQL/bulk-import protection
outside the ORM hook (H5 is a live instance of this class).

## Recommended repair order

1. **H1 + H2** (POS refund correctness: VAT, discount/tax share, credit-tender AR handling) —
   money leaves the business incorrectly today; same code area, fix together.
2. **H6** (accountant `reports.read`) — one-line grant change or permission swap; unblocks the
   finance role immediately.
3. **H3** (claim settlement posting + insurer-AR/write-off policy decision) — needs a small
   design decision (insurer receivable dimension vs write-off-on-rejection), then implementation.
4. **H4 + H5** (write-off zero-amount guard; bulk import through the service layer with real
   reference linkage, expiry validation and locks).
5. **M1 + M2 + M3** (purchasing/count concurrency and quantization) — schedule with the pending
   PostgreSQL concurrency validation work from the prior audit, since the same locks are implicated.
6. **M4 + M5 + M6** (2300 split, payroll reversal, clinical reversal paths) — chart-of-accounts
   change and new workflows; plan for migration of the shared 2300 balance.
7. **M7–M12 and the L-items** — hygiene pass.

## Verification commands

```sh
cd backend
ENVIRONMENT=test DATABASE_URL=sqlite+aiosqlite:///:memory: venv/bin/python -m pytest -q
# → 166 passed, 7 skipped during this analysis
```
