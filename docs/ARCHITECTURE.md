# Architecture

```text
Web / Flutter POS clients
        |
 local SQLite/IndexedDB command queue + read model
        |  push (idempotent commands) / pull (opaque outbox cursor)
FastAPI application
        |
 PostgreSQL primary -- append-only audit + outbox/change feed
        |
workers: notifications, accounting reports, backups, integrations
```

## Backend module structure

```text
app/
├── api/             HTTP controllers: auth, catalog, inventory, purchasing, POS, sync
├── models/          bounded-context ORM models
│   ├── identity.py
│   ├── user.py
│   ├── rbac.py
│   ├── organization.py
│   ├── catalog.py
│   ├── inventory.py
│   ├── purchasing.py
│   ├── sales.py
│   ├── accounting.py
│   ├── audit.py
│   └── sync.py
├── schemas/         request/response contracts split by module
├── services/        module service workflows and shared transaction primitives
├── core/            configuration, authentication, authorization, policy evaluation
└── db/              engine and session management
```

`models/domain.py` remains only as a backward-compatible re-export. New imports must target the bounded-context model module directly. Shared service primitives now live in `services/common.py`. Each service module owns its workflows: `inventory.py`, `purchasing.py`, `pos.py`, and `sync.py`; `transactions.py` is only a compatibility facade for older imports.

## Schema and test hardening

Alembic is configured under `backend/alembic`. `0001_baseline` bootstraps the current metadata; subsequent schema changes must be represented as explicit revisions. The application skips `create_all` when `AUTO_CREATE_SCHEMA=false`. Authorization policy contracts are covered in `backend/tests/test_authorization_policy.py`; integration tests should be added against PostgreSQL before production rollout.

Current backend tests also cover bounded-context model ownership, service exports, and the inventory receiving transaction in `backend/tests/test_module_boundaries.py` and `backend/tests/test_inventory_transactions.py`.

## Aggregate rules

1. Product quantities are changed only through stock movements. `stock_balances` is a projection and cannot be edited by clients.
2. A sale posts inventory, payment, and accounting entries in one database transaction.
3. Posted accounting journals and audit events are append-only; corrections use reversal entries.
4. Device commands are idempotent by `(tenant_id, command_id)`.
5. Deletes are soft deletes for business records. Audit events capture actor, device, request, before/after, and reason.
6. Offline writes are accepted only for operations whose policy permits it. Sensitive actions (price override, controlled medicine dispense, journal approval) require online approval or a configured supervisor token.

## Implemented command payloads

`inventory.receive` and `inventory.adjust` require `branch_id`, `product_id`, and `quantity`. Receive quantities must be positive; adjustments may be positive or negative but cannot drive stock below zero.

`sale.create` requires `branch_id`, `lines` (`product_id`, `quantity`, optional `unit_price`), and `payments` (`method`, `amount`). The server checks payment totals, decrements stock, records the sale and payments, posts a cash/revenue journal, and emits audit events in one transaction.

Inventory APIs and sync commands support `inventory.receive`, `inventory.transfer`, and `inventory.count`. Batch-aware receipts persist expiry and unit cost in `product_batches`; transfers create paired source/destination movements; stock counts persist expected, counted, and variance quantities and post only the variance movement.

Purchasing uses `suppliers`, `purchase_orders`, and `purchase_order_lines`. Orders move through `draft -> approved -> partially_received -> received`. A receipt cannot exceed outstanding line quantity; it updates stock and posts `Inventory asset` debit against `Accounts payable` credit. Offline commands `purchasing.create`, `purchasing.approve`, and `purchasing.receive` use the same service boundary.

POS uses `cash_sessions`, `sales`, `payments`, and `sale_returns`. A cashier session records opening cash, expected cash, closing cash, and variance. Explicit discounts and price overrides are separately authorized. Refunds prevent cumulative returns beyond sold quantities, restore stock, and post a reversing journal entry.

## Tenant presentation

Tenant identity is resolved by slug or custom domain. `tenant_settings` stores branding, enabled modules, and feature flags; the frontend applies these values as CSS variables and module configuration. This keeps tenant customization data-driven while retaining one deployable frontend codebase.

## Authentication boundary

Users are global identities. `tenant_memberships` maps a user to a tenant with a role and allowed branch IDs. JWT access tokens carry the tenant, role, and branch scope, while every protected request rechecks the active user and membership in the database. Owner/admin roles have all-branch access; other roles must have explicit branch membership. The public tenant resolver and signup endpoints are intentionally limited to tenant discovery and account creation; operational routes require authentication.

RBAC is represented by `permissions`, tenant-scoped `roles`, and `role_permissions`. Assignments support `allow` or `deny`; deny wins when multiple policies match. ABAC conditions support nested `all`/`any` expressions and `eq`, `neq`, `in`, `not_in`, `contains`, `gt`, `gte`, `lt`, `lte`, and `matches` operators over `actor`, `resource`, and `request` context.

Employee management is exposed under `/api/v1/employees`; accounting chart-of-accounts, journal posting, journal listing, and trial-balance reporting are exposed under `/api/v1/accounting`. The clinical bounded context currently provides tenant-scoped patients, encounters, prescriptions, and pharmacy dispensing under `/api/v1/clinical`. Dispensing uses the same inventory transaction boundary and cannot reduce stock below zero.

Example policy for a custom cashier role:

```json
{
  "permission_code": "sales.create",
  "effect": "allow",
  "conditions": {
    "all": [
      {"field": "request.total", "op": "lte", "value": 100000},
      {"field": "actor.attributes.shift", "eq": "cashier"}
    ]
  }
}
```

RBAC administration endpoints are `GET /api/v1/auth/permissions`, `GET /api/v1/auth/roles`, `POST /api/v1/auth/roles`, `PUT /api/v1/auth/roles/{role_id}/permissions`, and `PUT /api/v1/auth/memberships/{user_id}`. Only roles with `roles.manage` or `users.manage` may call them.

The permission catalog includes shared operations plus store, pharmacy, and hospital permissions. Global roles have `tenant_id = NULL` and can be assigned to memberships across tenants. Platform roles are reserved for platform administrators; business global roles such as `pharmacist`, `doctor`, and `store_manager` can be assigned by tenant administrators. New global permissions require the `platform_super_admin` role.

Authentication now supports expiring, single-use password-reset and email-verification tokens. Token material is stored only as SHA-256 hashes. Refresh tokens carry a server-side auth-session ID and are rotated on refresh; sessions can be listed and revoked from `/api/v1/auth/sessions`. Development responses may expose a one-time token until an email delivery provider is configured; production responses never do.

Synchronization uses registered devices, an append-only `sync_outbox`, and a compound cursor encoded from event creation time plus event ID. Every audit event creates an outbox event in the same transaction. `sync_commands` tracks attempts, retry state, last errors, and dead-letter status. Failed commands create reviewable `sync_conflicts`; operators can retry, reject, or resolve them through the sync API.

## Initial modules

`identity`, `catalog`, `inventory`, `sales`, `accounting`, `employees`, `audit`, and `sync` are separate modules sharing one transactional boundary. Clinical modules should be added as separate bounded contexts so patient data access can be restricted independently from retail operations.
