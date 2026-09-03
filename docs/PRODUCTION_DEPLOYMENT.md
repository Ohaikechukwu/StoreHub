# Production deployment

This stack is a public-cloud deployment. It expects managed PostgreSQL and Redis, images pinned by digest, and a TLS reverse proxy. It does not expose either data service.

## Before the release

1. Build the API and web images from the exact reviewed commit, scan them, publish them, and put their immutable digests in the deployment secret file. Build the web image with `NEXT_PUBLIC_API_URL=/edge-api` and `EDGE_API_UPSTREAM=http://api:8000`.
2. Provision PostgreSQL with encrypted storage, point-in-time recovery, a least-privilege application user, and a tested restore. Provision Redis with TLS and authentication.
3. Copy `.env.production.example` into the deployment secret manager. Generate distinct Fernet keys for MFA and tenant secrets. Use the real HTTPS application URLs. Include `api` in `ALLOWED_HOSTS` because the internal web proxy reaches the API by that Docker service name.
4. Place Caddy, Nginx, or an equivalent TLS proxy in front of `127.0.0.1:3000`. It must redirect HTTP to HTTPS, set HSTS after validation, and forward the public host only to the web container. Do not publish the API, PostgreSQL, or Redis ports. Configure the `/edge-api/api/v1/hospital/events/stream` Server-Sent Events path with response buffering disabled and a read timeout above 60 seconds; it carries authenticated live chat and notification signals.
5. Run database migrations once, before application rollout: `alembic upgrade head` from the API image with the same production environment. Do not enable `AUTO_CREATE_SCHEMA`.
6. Keep any unverified SMS or email provider disabled. Configure only the required provider environment variables (never tenant settings), deploy the communications worker, and complete a real staging delivery test before a tenant selects that route. Delivery receipts and provider callbacks must be verified separately before relying on them for clinical escalation.
   For Twilio receipts, set `TWILIO_STATUS_CALLBACK_URL` to the exact public HTTPS webhook path shown in `.env.production.example`; the application validates Twilio's signed callbacks and records the final delivery state. Never use SMS/email delivery as the sole channel for urgent clinical escalation.

## Launch and verify

From the deployment host, after loading the production secrets:

```bash
docker compose --env-file /secure/superstore.env -f docker-compose.production.yml config --quiet
docker compose --env-file /secure/superstore.env -f docker-compose.production.yml up -d
docker compose --env-file /secure/superstore.env -f docker-compose.production.yml ps
```

Run `scripts/production_readiness.sh` from the API image/environment with `API_BASE_URL` set to the public API URL. Then execute the clinical go-live runbook, including an owner login, tenant login, payment-webhook test for every enabled gateway, audit-event check, and a restore drill.

For offline or hybrid tenants, do not mark a store ready until its node has a recent healthy heartbeat in the platform console. A registered node alone is not sufficient.

## Rollback

Keep the previous API and web image digests. If release verification fails, scale down the new stack, restore the previous digests, run `docker compose ... up -d`, and verify health, login, and core workflows. Database migrations must be backward-compatible; take a database backup before every migration and use a tested migration-specific rollback plan instead of restoring blindly.
