# Superstore Health Suite

An offline-first management platform for supermarkets, pharmacies, clinics, and hospitals.

## Product boundaries

- Multi-branch inventory, stock movements, batches, expiry, reorder levels, and transfers.
- Point of sale with cash sessions, payments, returns, discounts, and receipt references.
- Accounting primitives: chart of accounts, journals, journal lines, and posting references.
- Employee management with roles, permissions, branch scope, and shift/cashier ownership.
- Immutable audit events for every business mutation.
- Offline-first clients: local command queue, idempotency keys, pull cursor, and conflict review.

The current vertical slice includes tenant/branch/product bootstrap endpoints, stock receiving/adjustment, sale posting with payments and balanced cash/revenue journal lines, employee and accounting primitives, audit events, and offline command execution. Clinical workflows (patients, encounters, prescriptions, lab, wards, and billing) remain separate bounded contexts.

## Run the backend

```bash
cd backend
python3 -m venv venv
. venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open `http://localhost:8000/docs`.

## Run the frontend

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

Open `http://127.0.0.1:3000`. The frontend uses Next.js 16.3, React 19, Tailwind CSS 4.3, and Lucide React. It loads tenant branding at login, refreshes the authorization context for permission-aware navigation, and displays an offline indicator while preserving the existing IndexedDB command queue.

## Vercel frontend with an ngrok backend

Do not expose the ngrok URL to browser API calls. The refresh session is an
HttpOnly cookie, so direct Vercel-to-ngrok calls are cross-site and will lose
the cookie (and ngrok's browser-warning header causes a CORS preflight).

Set these Vercel environment variables, then redeploy the frontend:

```dotenv
NEXT_PUBLIC_API_URL=/edge-api
EDGE_API_UPSTREAM=https://your-stable-tunnel.ngrok-free.app
```

`/edge-api/*` is rewritten by Next.js to `EDGE_API_UPSTREAM`; the browser only
talks to its own Vercel origin. Keep the backend cookie settings aligned with
that public path:

```dotenv
REFRESH_COOKIE_PATH=/edge-api/api/v1/auth
REFRESH_COOKIE_SECURE=true
REFRESH_COOKIE_SAMESITE=lax
CORS_ORIGINS=https://your-vercel-project.vercel.app
ALLOWED_HOSTS=your-stable-tunnel.ngrok-free.app
```

Use an ngrok reserved domain for anything beyond a short-lived demo. A free
random tunnel URL changes on restart, so Vercel's proxy will otherwise point
at a dead backend until it is redeployed with the new URL.

## Database migrations

Install dependencies, then initialize or upgrade the schema with:

```bash
cd backend
pip install -r requirements.txt
alembic upgrade head
```

Set `AUTO_CREATE_SCHEMA=false` in production. The development default remains enabled for a fresh local SQLite database, but production schema changes must be applied through Alembic before deploying the application.

For a new PostgreSQL database, `alembic upgrade head` installs the checked-in
`0103` schema baseline before applying later revisions. It does not build the
schema from live ORM metadata or stamp an empty database at head. Existing
versioned databases continue from their recorded revision. Do not use
`alembic stamp` to adopt a database that already contains application tables;
restore its migration history or migrate it through a reviewed recovery plan.

Create future revisions with:

```bash
alembic revision --autogenerate -m "describe the change"
alembic upgrade head
```

Run tests with `pytest` from the `backend` directory. The suite includes RBAC/ABAC policy checks, model-boundary checks, and an async inventory receiving transaction test.

## First API flow

1. `POST /api/v1/auth/signup` with tenant name, owner name, email, and password.
2. Use the returned access token to create a branch and product.
3. Push an `inventory.receive` command, then a `sale.create` command to `/api/v1/sync/push`.
4. Call `/api/v1/sync/pull?tenant_id=<id>` with the bearer token to rebuild the local read model.

Authentication endpoints are `/api/v1/auth/signup`, `/login`, `/refresh`, `/me`, and `/memberships/{user_id}`. Management and sync mutations require a bearer access token. Owners/admins can assign roles (`owner`, `admin`, `inventory_manager`, `accountant`, `cashier`, `staff`) and branch IDs through the membership endpoint. The legacy catalog tenant-creation endpoint remains for local development and should be disabled in production.

Synchronization requires device registration through `/api/v1/sync/devices`. Pull uses an opaque outbox cursor; failed commands expose retry, dead-letter, and conflict state through the `/api/v1/sync/commands` and `/api/v1/sync/conflicts` endpoints. Apply `alembic upgrade head` before running with `AUTO_CREATE_SCHEMA=false`.

Run the synchronization retry worker separately from the API:

```bash
cd backend
source venv/bin/activate
python -m app.workers.sync_worker
```

Use `python -m app.workers.sync_worker --once` for a single batch from cron or a deployment health check.

Staff administration adds `GET /api/v1/auth/memberships`, `POST /api/v1/auth/memberships/invite`, `PUT /api/v1/auth/memberships/{user_id}`, and `POST /api/v1/auth/password`. Invited users receive a temporary password and must change it on first login. The frontend session helpers are in `frontend/src/auth.ts`.

Authentication hardening includes encrypted TOTP MFA (`/api/v1/auth/mfa/setup`, `/mfa/enable`, `/mfa/disable`), expiring reset/verification tokens, refresh-session rotation, login attempt lockout, and authentication-event monitoring at `GET /api/v1/auth/events`. Configure `LOGIN_MAX_ATTEMPTS` and `LOGIN_LOCKOUT_MINUTES` for deployment-specific lockout policy. Production deployments must set separate Fernet keys for `MFA_ENCRYPTION_KEY` and `TENANT_SECRET_ENCRYPTION_KEY`.

Clinical record reads require a purpose and create a separate privacy access event. Set `AUDIT_RETENTION_DAYS` according to the applicable retention policy and schedule `python -m app.workers.maintenance --once`. PostgreSQL backups can be created with `scripts/backup_postgres.sh` and restored with `CONFIRM_RESTORE=YES BACKUP_FILE=... scripts/restore_postgres.sh`; protect `PGPASSWORD` and the backup directory through the deployment secret manager. Liveness is exposed at `/health/live` and database readiness at `/health/ready`.

Operational reports are available under `/api/v1/reports`: accounting, sales, inventory/expiry, pharmacy, and hospital. `/metrics` exposes Prometheus-compatible request counters; set `METRICS_TOKEN` to protect it and `REDIS_URL` for shared rate limits across API instances. See [docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md) before production deployment.

For a hospital/pharmacy/laboratory launch, run the read-only
`scripts/production_readiness.sh` preflight from the production API environment
and complete the evidence and sign-offs in
[docs/CLINICAL_GO_LIVE_RUNBOOK.md](docs/CLINICAL_GO_LIVE_RUNBOOK.md).

RBAC/ABAC is managed through tenant-scoped roles and permission assignments. Role permission rules support `allow`/`deny` effects and conditions over `actor`, `resource`, and `request` fields. Deny rules take precedence. Custom roles are created with `POST /api/v1/auth/roles` and configured with `PUT /api/v1/auth/roles/{role_id}/permissions`.

Frontend clients should call `GET /api/v1/auth/me/authorization` after authentication to obtain permission codes, deny rules, ABAC policies, branch scope, and attributes for menu visibility. This endpoint is a UI hint; every protected API operation independently evaluates authorization. See [docs/AUTHORIZATION.md](docs/AUTHORIZATION.md).

The global permission catalog covers common operations plus store, pharmacy, and hospital workflows. Seeded global roles include `store_manager`, `store_cashier`, `inventory_clerk`, `pharmacy_manager`, `pharmacist`, `pharmacy_technician`, `hospital_administrator`, `doctor`, `nurse`, `laboratory_technician`, `radiology_technician`, and `hospital_billing_officer`. Platform roles include `platform_super_admin` and `platform_support`.

Tenant owners/admins can assign the seeded business roles or create tenant-specific roles. Platform administrators can create new global permissions and global roles through `POST /api/v1/auth/permissions` and `POST /api/v1/auth/roles` with `is_global: true`.

Tenant branding is configured through `PUT /api/v1/catalog/tenants/{tenant_id}/settings` and resolved publicly through `/api/v1/catalog/tenant/resolve?public_id=<uuid>` (or `?slug=<slug>` / `?host=<custom-domain>` for integrations). Staff sign in through `/t/<public-uuid>/login`; that opaque public identifier is distinct from the internal tenant ID and loads branding before authentication.

## Annual licenses and payments

System licenses cap the number of companies an owner can create for 365 days. Every product module (Store, Inventory, Stock, Accounting, Hospital, Pharmacy, and Laboratory) is separately issued to a company for 365 days and must also be enabled in that company's Settings page. The platform super administrator creates the annual pricing catalog in Platform administration: every plan has a yearly price, company capacity, and any chosen combination of modules. Plans can be activated or deactivated without changing historic payments.

Provide the corresponding Paystack and/or Stripe keys through the deployment secret manager:

```dotenv
PAYSTACK_SECRET_KEY=...
STRIPE_SECRET_KEY=...
STRIPE_WEBHOOK_SECRET=...
LICENSE_PAYMENT_SUCCESS_URL=https://app.example.com/billing/status
LICENSE_PAYMENT_CANCEL_URL=https://app.example.com/subscribe
```

`/pricing` sends a buyer to `/subscribe`, preserving the selected plan through sign-in or workspace creation. `POST /api/v1/billing/checkout` then creates a hosted Paystack or Stripe checkout from that plan; client-supplied amounts are never accepted. Configure Paystack's webhook at `/api/v1/billing/webhooks/paystack` and Stripe's at `/api/v1/billing/webhooks/stripe`. A verified successful webhook activates the plan's entitlement for 365 days.

Set `JWT_SECRET` in `.env` before deployment. Access tokens default to 30 minutes and refresh tokens to 14 days. Passwords are stored as bcrypt hashes; refresh tokens are currently stateless and should be added to a revocation store for production logout and breach response.

Inventory operations are available through `/api/v1/inventory`: `GET /balances/{branch_id}`, `POST /receive`, `POST /transfers`, and `POST /counts`. The same receive, transfer, and count operations are supported offline with `inventory.receive`, `inventory.transfer`, and `inventory.count` commands. Receiving can record batch number, expiry date, and unit cost.

Purchasing operations are available through `/api/v1/purchasing`: supplier management, purchase-order creation, approval, order detail, and partial receiving. Offline clients can enqueue `purchasing.create`, `purchasing.approve`, and `purchasing.receive`; receiving updates inventory and posts accounts payable in the same transaction.

POS operations are available through `/api/v1/pos`: open/close cash sessions, create sales, and refund sale lines. Sales require `sales.create`; discounts and explicit price overrides require their separate permissions; refunds restore inventory and post a reversing revenue/cash journal. Pharmacy invoices are available under `/api/v1/clinical/pharmacy/invoices`, and hospital invoices under `/api/v1/hospital/billing/invoices`, including payment posting.

## Offline synchronization contract

Clients write business commands locally and send them to `POST /api/v1/sync/push` when online. Every command has a client-generated `command_id`; the server stores it idempotently in the sync inbox. Clients then call `GET /api/v1/sync/pull?cursor=<last_cursor>` to receive ordered audit changes. Stock and accounting writes are server-validated transactions; conflicts are returned as reviewable records and are never silently overwritten.

## Store-local nodes (in progress)

The browser IndexedDB queue remains the existing short-term offline layer. The
platform is now also gaining a separate store-local architecture: a physical
store will run its own FastAPI service and PostgreSQL database, with a
supervised agent that communicates only with the cloud edge API. It never
connects to the cloud database directly.

Platform super administrators enroll a node through `POST /api/v1/edge/nodes`,
assigning it to one tenant and one or more active branches. The returned secret
is displayed once. Nodes authenticate with that credential to send health
reports, ordered/idempotent replication envelopes, and backup manifests. The
cloud records these in dedicated edge inbox/outbox/checkpoint tables; this is
intentionally separate from the legacy browser sync tables.

The initial runtime is in [`deploy/store-node`](deploy/store-node/README.md).
It auto-starts local Postgres, the local API, and an edge agent. POS checkout,
cash-session open/close, sale refund, purchase-order create/approve/receive,
supplier-invoice draft/edit/post, core clinical intake/prescription/dispense/
insurance claims/pharmacy billing, hospital clinical billing/admissions/discharge/
nursing notes/laboratory/radiology results, inventory receipt, transfer, and
stock count append an ordered command to the local
PostgreSQL outbox in the same transaction as the business write. The cloud
validates the assigned branch, actor permission, and idempotency before applying
each command. Wards and beds are synced as cloud-owned reference data; local bed
occupancy is retained while an admission is pending.

On first contact, the agent bootstraps the assigned branches, users, catalogue,
suppliers, cash points, stock, and batches. Later cloud changes to branches,
catalogue, suppliers, cash points, tenant settings, and memberships are sent as ordered refresh
notifications. A refresh never replaces local stock, batches, sales, or cash
sessions that may still be awaiting cloud acknowledgement.

Each store node creates periodic local PostgreSQL dumps. After its outbox is
fully acknowledged, the agent obtains a short-lived, node-scoped upload URL,
streams the backup to the cloud's S3-compatible object store, and submits a
size/SHA-256 manifest. Configure `EDGE_BACKUP_S3_BUCKET`,
`EDGE_BACKUP_S3_REGION`, `EDGE_BACKUP_S3_ACCESS_KEY_ID`, and
`EDGE_BACKUP_S3_SECRET_ACCESS_KEY` on the cloud; set
`EDGE_BACKUP_S3_ENDPOINT_URL` for OCI Object Storage compatibility. Store
nodes receive only an expiring upload URL, never cloud object-storage secrets.

Store-node updates are controlled releases: a platform administrator publishes
an immutable image digest and assigns it only to selected nodes. The node stages
the release but never self-updates. A local operator reviews the staged release
and runs [`apply-staged-release.sh`](deploy/store-node/apply-staged-release.sh)
to pin the image and restart API/agent services; the replacement agent reports
the release as applied. This supports a deliberate canary rollout instead of a
fleet-wide automatic push.

Do not yet treat this as a complete production local replacement for every
cloud business write.

## Important production requirements

Use PostgreSQL, Redis-backed job workers, encrypted device storage, TLS, backups, device registration, approval workflows, and local regulatory review before handling real patient or financial data.
