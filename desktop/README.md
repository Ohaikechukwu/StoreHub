# Store Hub & Till — desktop packaging blueprint

The offline vision: **one bundled app, licensed per PC**. In each store, one
PC is the **Hub** (server role); every other PC is a **Till** (sales point).
All PCs live on the store's own router/LAN, so trading never touches the
internet. When internet appears, the Hub syncs to the cloud, and the owner
sees every store from anywhere.

## Roles

| | Hub (server PC) | Till (sales point PC) |
|---|---|---|
| Runs | Local PostgreSQL + FastAPI + staff web UI | Light shell app (Tauri) pointing at the Hub |
| Needs internet | No (syncs when available) | Never |
| Licensed as | Free with the company plan (one per branch) | **One licensed POS terminal per PC** — this is the existing `cash_point_limit` / terminal-slot model in Platform → licensing |
| Identifies as | Enrolled store node (`EDGE_NODE_ID`/`EDGE_NODE_SECRET` from Platform → Store nodes) | A numbered terminal slot at its branch |

A till PC occupying a terminal slot is exactly how the current system already
bills per POS: the annual plan carries a terminal allowance, slots are placed
at branches by platform administrators, and a cashier session must hold a
slot. The Hub is the store's node; tills are the plan's terminals.

## Network shape (per store)

```
router (LAN only; no port-forwarding needed)
 ├── Hub PC   http://192.168.x.2:3000   (staff UI + API + PostgreSQL)
 ├── Till PC 1  → StoreHub shell → http://192.168.x.2:3000
 ├── Till PC 2  → StoreHub shell → http://192.168.x.2:3000
 └── (edge agent on Hub syncs to cloud when internet returns)
```

The Hub binds its web/API to the LAN (`STORE_WEB_BIND=0.0.0.0` in the store
node `.env`, LAN IPs added to `ALLOWED_HOSTS`). Postgres itself stays bound to
localhost on the Hub — tills never touch the database, they only talk HTTP to
the Hub API. Everything a till needs (users with password hashes, catalogue,
stock, cash points) already replicates to the Hub at first contact, so
login/checkout/receipts work with the router unplugged.

## Directory layout

- `till/` — Tauri v2 shell for Till PCs. First run: enter the Hub address
  (e.g. `http://192.168.x.2:3000`); it is saved and reopened full-screen on
  every boot. Packaging: `npm run tauri build` on Windows produces the
  `.msi`/`.exe` installer.
- `hub/` — Hub packaging for Windows: an install script that sets up embedded
  PostgreSQL, the backend service, and the staff web UI as auto-start
  services, plus an enrollment step into the cloud.

## Build & rollout order

1. **Hub on a Windows PC** — run `hub/install-hub.ps1` (see that file), then
   enroll the node in Platform → Store nodes and paste the credentials into
   the Hub configuration.
2. **Tills** — install the Till shell on each sales-point PC, enter the Hub
   address, sign in with staff credentials, and open a cash session on the
   terminal slot assigned to that PC.
3. **Sync** — configure the cloud edge URL in the Hub `.env`; the edge agent
   drains the local outbox whenever internet is present.
