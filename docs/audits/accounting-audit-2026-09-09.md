# Accounting audit and remediation — 9 September 2026

## Assessment

The core ledger has been materially hardened and the accounting workspace rebuilt. This is a **code and isolated-test audit**, not an audit of the organisation's production books, a statutory-compliance certification, or an unconditional production-readiness sign-off.

No live transactions were edited, no historical journals were backfilled, no migrations were applied, and nothing was deployed. Existing unrelated worktree changes were preserved. These changes require a coordinated backend/frontend release.

## Findings and changes

| Finding | Remediation | Status |
| --- | --- | --- |
| Sub-cent manual amounts could round differently after balance validation | Exact finite two-decimal amounts, positive balanced totals, one-sided lines and schema precision limits | Fixed |
| Free-form account types and protected control accounts could undermine reporting | Account-type validation, reserved-code type checks, inactive/tenant checks and explicit control-account restrictions | Fixed |
| Operational journals could omit accounting dates and evade fiscal-period checks | Shared ORM insertion control assigns company-local business dates and enforces configured open periods for operational and manual journals | Fixed for ORM insertions; historical rows remain unchanged |
| Manual approval did not fully revalidate the journal | Row locks, independent reviewer enforcement, date/period/account checks and balance revalidation | Fixed |
| Incorrect pending journals had no rejection path | Permission-gated rejection with audited reason; rejected entries remain unposted and do not block closure | Fixed |
| Generic reversals could disconnect source stock/subledgers from the ledger | Accounting reversals limited to manual journals; source transactions must use their source workflow | Fixed |
| Corrections to closed-period manual entries were blocked | Equal-and-opposite reversal can be dated in a later open period; original remains intact; both posting and approval permissions required | Fixed |
| Manual bills/invoices had invalid model fields and no reliable recognition journal | Tenant-scoped contact validation, duplicate reference check, explicit offset account/date, balanced source journal linkage | Fixed |
| Settlements could use inventory/AR as payment accounts or repeat allocations | Active system cash/clearing account restriction, source linkage validation, duplicate-reference and balance/date checks under document locks | Fixed |
| Date-filtered GL omitted opening balances; trial balance showed gross movement instead of closing balances | Opening-inclusive running balances and net closing debit/credit balances; activity fields retained separately | Fixed |
| P&L dates, cumulative balance sheet and equity did not agree | Period P&L, cumulative position, credit-normal presentation, unclosed earnings in equity and explicit balance checks | Fixed |
| Main Reports workspace used a separate inconsistent financial calculation | Both workspaces share the same financial reporting implementation | Fixed |
| Profit was labelled as cash flow | Removed fabricated operating cash flow; actual system cash/clearing movements shown with an explicit non-statutory label | Misrepresentation fixed; classified cash-flow statement outstanding |
| Bank matching used float tolerance and allowed journal reuse | Exact Decimal matching, account-level serialization, one journal per account across statements, ambiguity handling and tenant checks | Fixed in application workflow |
| Bank statements had no controlled completion step | Finalisation requires every line matched and opening + movements = closing, then locks the statement | Fixed |
| Income budget actuals had the wrong sign; department budgets duplicated whole-account actuals | Credit-normal actuals, unique account lines, allocation review, audited approval; unsupported department actuals return unavailable | Fixed; department dimension not implemented |
| Expense tax debited account 2100, which payroll uses for PAYE | Tax-bearing expense postings now fail with an actionable error before creating records; no guessed tax-recovery policy | Safeguarded; tax configuration remains a release blocker for this workflow |
| All expense payment methods reduced cash | Expense payment method now selects cash/card/bank-transfer/mobile-money ledger account; exact-cent validation | Fixed |
| Historical anomalies were not visible | Read-only GL/AP/AR control reconciliation, unlinked-document, undated-journal, cross-tenant-line and unbalanced-journal counts | Added |
| Aging could imply a reconstructed historical balance | API explicitly labels current outstanding balances aged against the selected date | Disclosure fixed; historical aging reconstruction outstanding |
| UI exposed unsuitable actions, bare modals, optional approval and inconsistent formatting | Multi-line journal editor, independent review/reject flow, granular permission visibility, native modal focus management, in-dialog errors, duplicate-submit locks, two-decimal amounts, filters and CSV exports | Fixed in accounting workspace |
| Mobile report tables were not keyboard-accessible | Labelled, focusable horizontal-scroll regions | Fixed |

## Behaviour and compatibility notes

- Manual journals always enter pending approval; the compatibility field `requires_approval` cannot bypass this.
- Once a tenant has fiscal periods, **all new operational journal insertions need an open period covering the accounting date**. Ensure the next period is open before enabling a new month's operations. With no periods configured, legacy operational onboarding remains allowed, but manual journals and accounting settlements require a period.
- Legacy null-date journals use their stored creation date in reports and are identified as legacy. This is a fallback, not a reviewed historical accounting-date migration.
- Manual payable/receivable creation now requires `offset_account_id` and `entry_date`. Only use it for documents not already recorded in purchasing, POS or clinical billing.
- Generic settlement is restricted to linked manual documents, purchase receipts and POS-credit sources. Clinical and unsupported/unlinked legacy documents require their source workflow or accountant review.
- Cash/settlement accounts currently use system codes 1000, 1010, 1020 and 1030. This is not configurable multi-bank/cash-equivalent classification.
- Rejections preserve entries and use audit events for reasons. Reversals preserve originals and create linked opposite entries; there is no deletion-based correction workflow.
- Period closure checks pending and unbalanced journals. It does **not** perform an automatic year-end retained-earnings transfer or certify subledger reconciliation.
- The integrity panel is a current-state diagnostic, not a date-filtered/historical reconciliation.
- Bank finalisation verifies the entered statement and its matches. Outstanding cheques/deposits, many-to-many/partial matches, statement import, bank feeds and a full bank-to-book reconciliation schedule are not implemented here.
- Tax-bearing expenses are deliberately unavailable until the input-tax policy/account mapping is reviewed. Do not remove tax from a taxable expense to evade the safeguard. Existing tax-bearing expense history has not been altered.

## Verification

- Full backend regression suite: **144 passed, 3 skipped**. The skipped tests require an explicitly configured PostgreSQL test database.
- Dedicated accounting regressions cover exact cents, opening balances, period/cumulative statements, non-cash income, legacy dates, operational period locks, independent approval, protected accounts, source reversals, later-period reversals, rejection/closure, recognition and allocations, tenant isolation, exact bank matches/finalisation, report parity, integrity diagnostics, expense routing and reversal permissions.
- Accounting frontend ESLint: passed without errors or warnings.
- Browser tests use synthetic data and intercept every API write. **15 desktop/mobile snapshots** passed automated WCAG A/AA checks with no detected violations, page overflow or JavaScript runtime errors. They also check approval visibility, own-journal restrictions, source reversal restrictions, payment-account filtering, budget allocation review, in-dialog failure feedback, busy-state dismissal protection, consistent report dates and read-only permissions.
- TypeScript and an earlier default production build passed. A later Turbopack build hit an environment-local CSS worker port-binding restriction, including after escalation. **Final production build passed using the supported webpack mode** (`npm run build -- --webpack`); the application build configuration was not changed.
- Source whitespace checks and targeted Python undefined/unused-symbol checks passed.

Reproducible commands:

```sh
# backend — uses isolated in-memory test databases
ENVIRONMENT=test DATABASE_URL=sqlite+aiosqlite:///:memory: venv/bin/python -m pytest -q

# frontend
./node_modules/.bin/eslint src/app/accounting scripts/accounting-audit-browser.mjs
./node_modules/.bin/tsc --noEmit
node scripts/accounting-audit-browser.mjs
npm run build
# Supported verification alternative if the local Turbopack worker cannot bind:
npm run build -- --webpack
```

Browser harness dependencies are outside the application, under `/tmp/superstore-ui-audit/node_modules`; screenshots/results are in `/tmp/superstore-accounting-audit`. The harness targets localhost only and must not be repointed at production.

## Required before production accounting sign-off

1. **Confirm the jurisdiction, reporting framework and tax policy with the accountant.** Configure reviewed input/output tax, withholding and recovery mappings; assess existing postings to 2100 before making any approved correction.
2. **Review actual books on a staging copy.** Reconcile AP/AR controls, inventory valuation and payroll/clinical balances; investigate undated, unlinked, unbalanced or cross-tenant exceptions. Do not force balances to agree with unsupported adjustment entries.
3. **Validate PostgreSQL concurrency and failure recovery.** Exercise simultaneous approval/close, settlement retries, matching across statements and initial account creation. Application row locks are present, but SQLite tests do not establish PostgreSQL lock behaviour. Direct SQL/import paths are not protected by the ORM hook.
4. **Complete the statutory reporting layer.** Reviewed cash-flow classifications, changes in equity, comparatives, notes/disclosures, tax reporting and year-end procedures are still required where applicable. A balance sheet and P&L alone do not establish IFRS compliance; the IFRS Foundation's [IAS 1 overview](https://www.ifrs.org/issued-standards/list-of-standards/ias-1-presentation-of-financial-statements/) describes the complete set.
5. **Confirm framework/version applicability rather than assuming it.** If IFRS for SMEs is appropriate, the [IFRS Foundation's 2025 update](https://www.ifrs.org/news-and-events/news/2025/02/iasb-issues-major-update-smes-accounting-standard/) states the third edition is effective for annual periods beginning on or after 1 January 2027, with early application permitted. Local eligibility/adoption and any other presentation-standard transition still need review.
6. **Stage deployment and acceptance.** Back up first, deploy matching API/UI versions, configure open periods and trained independent approvers, then exercise purchasing → payable → settlement, credit sale → receipt, expense → bank match, and period close. Validate large-ledger performance: several list/report routes still return full result sets and do not yet provide server-side pagination/streamed exports.

Additional capabilities not completed in this pass: configurable multi-bank accounting, foreign-currency revaluation, fixed-asset/depreciation registers, department/project journal dimensions, recurring/accrual schedules, full document credit-note/void workflows and historical allocation-based aging. Their priority depends on the organisation's scope.

## Follow-up: mixed-version deployment regression

The deployed browser reported a 404 for `/edge-api/api/v1/accounting/controls` and a render error reading `cash_movement.basis`. The financial-reports screen assumed the new JSON contract was always present; an older response has no `cash_movement`. The controls 404 is a separate missing-route/upstream issue. Local source registers the route, but this follow-up did not deploy or inspect authenticated production responses.

Financial reports and ledger controls now validate runtime response shapes before storing/rendering them. Missing routes produce a clear backend deployment/upstream message; incompatible figures are withheld rather than substituted with zeros or inferred cash flow. Network/permission errors retain their original feedback. Users can refresh after the matching backend is available.

The browser regression harness now covers the 404, missing cash movement, legacy statement shape, null reports, malformed rows, missing opening balances, malformed controls, and recovery to a compatible backend. **19 browser snapshots passed**, including the existing workflows, with no detected accessibility violations, page overflow or runtime errors. TypeScript, targeted frontend lint and the production webpack build passed. The deployed frontend and backend still require coordinated updates; this patch does not itself resolve the production route's 404.
