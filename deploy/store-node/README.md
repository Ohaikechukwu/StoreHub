# Store node deployment (foundation)

This Compose stack runs a dedicated local PostgreSQL database, FastAPI service,
local staff web application, and an automatically restarting cloud edge agent
for one physical location. Staff browsers use the local web application; it
proxies every business request to the on-site API. It does not expose Postgres
outside the Docker network and has no route to the cloud database. Only the
edge agent communicates with the cloud edge API.

## Enroll and configure

1. A platform administrator enrols a node in **Platform → Store nodes** (or
   with `POST /api/v1/edge/nodes`), selecting its tenant and active branch IDs.
   The screen shows a one-time installation bundle: `EDGE_NODE_ID`,
   `EDGE_NODE_SECRET`, and `EDGE_BRANCH_IDS`. Save it in the store's protected
   configuration; the secret cannot be recovered or shown again.
2. Copy `.env.example` to `.env` on the store machine and insert distinct local
   database/JWT secrets plus the cloud node credentials.
3. Start from this directory with `docker compose up -d`.
4. Check `docker compose ps` and `docker compose logs edge-agent`. Open
   `http://localhost:3000` on the node machine. The cloud platform can inspect
   node health through `GET /api/v1/edge/nodes`.

The default API and web bind addresses are loopback. Exposing the web app to a
LAN requires an explicit `STORE_WEB_BIND`, firewall policy, and TLS reverse
proxy. Keep `STORE_API_BIND` loopback: staff browsers access it through the
same-origin local web proxy. Do not publish Postgres or the node secret.

## Current scope

The agent reports local database/disk health and establishes an authenticated,
ordered exchange with the cloud. POS checkout, cash-session open/close, sale
refund, purchase-order create/approve/receive, supplier-invoice draft/edit/
post, core clinical intake/prescription/dispense/insurance claims/pharmacy
billing, hospital clinical billing/admissions/discharge/nursing notes/ward and
bed setup/laboratory catalogue and results/radiology results, inventory receipt, transfer, and stock count
append a replayable
command to the local PostgreSQL outbox in the same transaction as the business
write. The agent sends one command at a time and the cloud validates its branch,
actor permission, and idempotency before applying it.

On first contact the node downloads its assigned branches, users, catalogue,
suppliers, cash points, stock, batches, wards, beds, tenant modules, and HMO
policy. Cloud changes to catalogue, suppliers, branches, cash points, tenant
settings, HMO policy, or memberships subsequently trigger an ordered safe
reference refresh. A local tenant administrator can also update the offline
HMO policy; the change enters the local outbox and is validated again by the
cloud. Ward/bed setup and laboratory catalogue changes likewise use stable IDs
and ordered local commands. It does not overwrite local sales, cash sessions, stock, or batches
while those transactions may still be pending.

The agent also creates a periodic local `pg_dump` in the `store-backups`
volume. Once every local outbox command is cloud-acknowledged, it requests a
short-lived upload URL, streams the dump to cloud object storage, and records
the SHA-256 manifest. Set `EDGE_BACKUP_INTERVAL_SECONDS` to tune the cadence.
The cloud deployment must configure `EDGE_BACKUP_S3_BUCKET`,
`EDGE_BACKUP_S3_REGION`, `EDGE_BACKUP_S3_ACCESS_KEY_ID`,
`EDGE_BACKUP_S3_SECRET_ACCESS_KEY`, and, for OCI or another S3-compatible
provider, `EDGE_BACKUP_S3_ENDPOINT_URL`. The node never receives those cloud
object-storage credentials.

## Controlled staged updates

Platform administrators create a release with an immutable image reference
(`image@sha256:...`), publish it, and explicitly assign only selected nodes via
the edge release API. Assignment stages a signed descriptor at
`state/pending-release.json`; it does not download images, change `.env`,
restart containers, or update another node. The descriptor is HMAC-signed with
the node's enrollment secret (the cloud stores only its hash; the agent
re-derives the same key locally), and the agent refuses to stage any release
whose signature does not verify — tampering or injection dies on the node.

After review and local approval, an operator runs `bash ./apply-staged-release.sh`.
The script:

1. saves the currently running image and version to `state/previous-release.json`
   before changing anything;
2. pins `STORE_IMAGE` and `STORE_APP_VERSION`, pulls only the API/agent image,
   and restarts those services under `docker compose up -d --wait`;
3. treats the release as successful only when the API healthcheck actually
   passes (default 180s budget, override with `HEALTH_TIMEOUT=...`);
4. automatically restores the previous image if the health gate fails.

If a release misbehaves after a nominally successful apply, revert manually
with `bash ./apply-staged-release.sh --rollback`. The newly running agent then
reports the release (or rollback) to the cloud. This enables a canary node,
health verification, and a deliberate rollout before assigning the release
elsewhere.

Transport security: the agent refuses to start — and refuses every request —
when `EDGE_CLOUD_URL` is not `https`, and rejects any non-HTTPS backup upload
URL. The node's enrollment secret and full customer/clinical dataset cross
this connection; plaintext is never acceptable.

Do not yet treat this as a complete production local replacement for every
cloud business write.
