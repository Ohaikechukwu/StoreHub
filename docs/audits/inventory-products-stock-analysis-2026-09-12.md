# Inventory, Products & Stock — API↔UI analysis — 12 September 2026

## Boundary check (completeness review)

After the fixes below, the adjacent seams were re-examined to establish what
"all" honestly covers:

- **Route-scan completeness**: the original enumeration missed HTTP DELETE
  methods. The full scan (all routers) found 11 DELETE routes; every one in the
  inventory/POS/purchasing boundary is wired and none is a raw delete — the POS
  `DELETE /sales/{id}` and `/returns/{id}` verbs are the admin-gated, audited
  void operations over `void_sale`.
- **`product_barcodes` (migration 0015)**: adds only the `products.barcode`
  column plus a tenant-unique constraint — no orphan table. Barcode is
  surfaced in the products editor/list, POS search, and the health endpoint.
- **POS catalogue loading**: POS uses its own `/pos/products` endpoint with
  dynamic search and barcode lookup — not affected by the catalogue page cap.
- **Purchasing**: all 15 routes have UI callers; PO creation deliberately goes
  through `POST /orders/invoice-draft` (supplier-invoice-first). The plain
  `POST /orders` draft-creation route has no UI caller — kept as an API-client
  path, now documented as intentional.
- **One residual found and fixed**: the pharmacy prescription dialog loaded the
  catalogue once with `?limit=200`, which the endpoint silently clamps to
  **100** — medicines beyond the first 100 alphabetically could not be
  prescribed from the UI. The prescription dialog now has a debounced
  catalogue search (`query`, 250 ms, 2-character minimum, 20 results) feeding
  every Medicine dropdown, with previously picked medicines always kept as
  options. Products remain capped server-side by design ("never transfers the
  full catalogue").

## Remediation outcome (same day)

All missing dots were wired, backend and UI together:

| Dot | Fix | Status |
| --- | --- | --- |
| D1 counts write-only | `GET /inventory/counts` (recent counts, branch filter, line counts) and `GET /inventory/counts/{id}` (lines with expected/counted/variance + linked variance journal); the inventory page's count panel is now a **multi-line count sheet** — add products from a picker, book quantity shown per row, live per-row and total variance, one posting — plus a **Recent counts** history table with an inline Review expansion | Fixed |
| D2 transfers write-only | `GET /inventory/transfers` (branch filter matches either leg, capped, lines with batch numbers); the transfer panel gains a **Recent transfers** history table (from → to, items, reference, status) | Fixed |
| D4 balances unbounded | `GET /balances/{branch_id}` accepts `query` (name / stock code / barcode) and a capped `limit` (1–1000; omitted = legacy full listing) | Fixed |
| D3 auto-classify orphan | Surfaced on the products page ("Auto-classify legacy items", `catalog.product.update` gated, confirm-guarded, never overwrites existing assignments); notice reports the updated count | Fixed |
| D6 copy drift | Write-off panel now says "debit inventory adjustments (expired & damaged stock)" | Fixed |

Regression coverage: `tests/test_inventory_history_endpoints.py` — counts
list + detail (variances and journal linkage), transfer history with either-leg
branch filtering, balances search and limit. Full backend suite after this
pass: **195 passed, 9 skipped**. Frontend: eslint 0 errors on the touched
pages (2 pre-existing `exhaustive-deps` warnings unchanged), `tsc --noEmit`
clean.

---

## Original analysis

A cross-reference of every backend route against every frontend call (both
directions) for the inventory / product-catalogue / stock domain, following the
accounting remediation passes. Focus: the "missing dots" between API and UI.

## Method

- Enumerated all routes in `app/api/inventory.py` (9) and `app/api/catalog.py`
  (product/branch/category/settings routes).
- Enumerated every `api.get/post/put/patch` call in `frontend/src/app/**`,
  including template-literal paths.
- Read the inventory page (876 lines), products page (238 lines), and the
  relevant service functions and models.

## What is fully connected (verified, no gaps)

- **All 9 inventory routes have UI consumers**: balances, health,
  batches (write-off picker), write-offs (post + per-branch history), receive,
  bulk-receive, transfers, counts. No orphaned inventory endpoints.
- **Products domain is complete end-to-end**: create (POST) / update (PUT)
  with price-change reason, server-side paginated search across name / stock
  code / barcode, CSV import with resumable batches and skip-existing, bulk +
  per-row service-area classification with counts, category manager
  (create / deactivate / reactivate), and a price-history audit dialog per
  product.
- **POS checkout is already restricted to approved tax rates** (select fed
  from `/api/v1/taxes`) — the M8 backend rule matched existing UI.
- **Purchasing linkage**: the products workspace advertises and links the
  controlled flow product → PO → receipt → POS activation; purchasing page
  performs PO receiving.
- **Reports** cover expiry watch (buckets + expiring batches), low-stock /
  out-of-stock (reorder-level aware), stock movement drill-down, and inventory
  valuation at cost and retail.
- The write-off batch picker carries expiry date and unit cost, ordered by
  expiry, with an `expired_only` filter available.

## Missing dots

**D1 — Stock counts are write-only, and the UI can only count one product at a
time (High, inventory control).**
`POST /inventory/counts` exists but there is **no GET endpoint for counts
anywhere**. `StockCount` / `StockCountLine` rows are stored (with expected vs
counted vs variance) and the accounting side posts two-direction variance
journals — yet nobody can ever *review* a past count: no history list, no
variance review screen, nothing. Worse, the inventory page posts a count with
exactly one line (`lines: [{...}]`), while the backend model and the
accounting postings are designed for a full count sheet. The
physical-verification loop has no read side and a truncated write side.

**D2 — Transfers are write-only (High, traceability).**
`POST /inventory/transfers` moves stock atomically between branches (locked,
FEFO or exact batch), and `StockTransfer` / `StockTransferLine` rows carry a
status — but there is **no GET /inventory/transfers** and no UI history. When
stock goes missing between branches, the only in-app trace is generic audit
events. An inter-branch movement ledger is recorded and never shown.

**D3 — Orphaned endpoint: `POST /catalog/products/service-area/auto-classify`
(Medium).**
A deliberate bulk helper that classifies only legacy products never assigned an
area (docstring documents the caution) — but **zero frontend callers**. Either
surface it as an admin action on the products page (with a confirm dialog and
an "unclassified products" count) or document it as operator-API-only; today it
is invisible capacity.

**D4 — Unbounded balances endpoint vs "no catalogue-size limit" import
(Medium, performance cliff).**
`GET /inventory/balances/{branch_id}` returns **every active product** for a
branch with no limit or search. The catalogue got server-side pagination in the
scaling work (products page paginates), and the import dialog advertises "no
catalogue-size limit" — but the inventory screen and the transfer/count product
pickers consume the unbounded balances list, so a few thousand SKUs will make
the inventory workspace and its dropdowns degrade. Missing: a limit/search
parameter and lazy-search pickers.

**D6 — Copy drift in the write-off panel (Low).**
The write-off section still says the posting debits "expired/damaged stock
expense" — after the M3 remediation the account's default name for new tenants
is "Inventory adjustments". Cosmetic, but it teaches staff the wrong account
name.

## Recommendations (fix order)

1. **D1**: add `GET /inventory/counts` (list) and `GET /inventory/counts/{id}`
   (lines with expected/counted/variance), and upgrade the count panel to a
   multi-line count sheet (branch → products with book quantities pre-filled →
   counted quantity per row → one posting). The backend already supports all
   of it; this is purely the missing read side + UI.
2. **D2**: add `GET /inventory/transfers` (list with status, branches, lines)
   and a history table in the transfer panel.
3. **D4**: add `limit` + `query` parameters to the balances endpoint (capped),
   and switch the pickers to search-as-you-type; keep the default behaviour for
   small catalogs.
4. **D3**: surface auto-classify as a confirm-guarded admin action on the
   products page, or delete it — decide explicitly.
5. **D6**: update the write-off panel copy to "Inventory adjustments".

## Verification

Static cross-reference only; no code changed in this pass. Endpoint list from
the routers; frontend calls enumerated with grep across `src/app/**` including
template literals; findings read against `app/services/inventory.py`,
`app/models/inventory.py`, and the two page sources.
