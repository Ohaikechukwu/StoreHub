# StoreHub — Windows installer for the Hub (server) PC.
# Sets up: embedded PostgreSQL, the backend API service, and the staff web UI,
# all auto-starting on boot, bound to the store LAN.
#
# Run in an elevated PowerShell on the Hub PC:
#   Set-ExecutionPolicy Bypass -Scope Process; .\install-hub.ps1
#
# Prerequisites bundled next to this script by the release build:
#   pgsql\        portable PostgreSQL binaries (initdb/pg_ctl)
#   backend\      the FastAPI app + venv\ (portable Python, site-packages ready)
#   web\          node.exe + server\ (built staff web, standalone output)
#   nssm.exe      service helper
#
# Secrets are generated fresh on THIS machine at install time and written to
# backend\.env (loaded by the backend's pydantic settings) — nothing secret is
# baked into the downloadable package.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$DataDir = Join-Path $env:ProgramData "StoreHub\pgsql"
$Port = 5432
$ApiPort = 8000
$WebPort = 3000

Write-Host "== StoreHub installer =="

function New-Secret([int]$Bytes) {
  $b = New-Object byte[] $Bytes
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  $rng.GetBytes($b)
  # Hex: safe in URLs, env values and connection strings without escaping.
  ([System.BitConverter]::ToString($b)).Replace("-", "").ToLowerInvariant()
}

$dbpw = New-Secret 24
$jwt = New-Secret 48

# 1. Initialise the local database once.
if (-not (Test-Path (Join-Path $DataDir "PG_VERSION"))) {
  Write-Host "Initialising local database at $DataDir"
  $DbPwFile = Join-Path $Root ".dbpw"
  Set-Content -Path $DbPwFile -Value $dbpw -Encoding ascii
  & "$Root\pgsql\bin\initdb.exe" -D $DataDir -U storehub -E UTF8 `
    --pwfile="$DbPwFile" --auth-host=scram-sha-256 --auth-local=trust | Out-Null
}

# 2. Start PostgreSQL and register it as an auto-start service.
& "$Root\pgsql\bin\pg_ctl.exe" -D $DataDir -o "-p $Port" -l "$DataDir\hub.log" start
& "$Root\nssm.exe" install StoreHubDB "$Root\pgsql\bin\pg_ctl.exe" "-D $DataDir runservice -p $Port"
& "$Root\nssm.exe" set StoreHubDB AppDirectory $DataDir
& "$Root\nssm.exe" set StoreHubDB Start SERVICE_AUTO_START

# 3. Create the application database (no-op if it already exists).
$env:PGPASSWORD = $dbpw
& "$Root\pgsql\bin\createdb.exe" -h localhost -p $Port -U storehub storehub 2>$null

# 4. Application configuration — backend reads .env from its working directory.
$envLines = @(
  "DATABASE_URL=postgresql+psycopg2://storehub:$dbpw@localhost:$Port/storehub"
  "JWT_SECRET=$jwt"
  "AUTO_CREATE_SCHEMA=false"
)
Set-Content -Path (Join-Path $Root "backend\.env") -Value $envLines -Encoding ascii

# 5. Apply the schema, then register the API service (working dir = backend so
#    .env and alembic.ini resolve).
Push-Location "$Root\backend"
& .\venv\python.exe -m alembic upgrade head
& "$Root\nssm.exe" install StoreHubAPI "$Root\backend\venv\python.exe" "-m uvicorn app.main:app --host 0.0.0.0 --port $ApiPort"
& "$Root\nssm.exe" set StoreHubAPI AppDirectory "$Root\backend"
& "$Root\nssm.exe" set StoreHubAPI Start SERVICE_AUTO_START
Pop-Location

# 6. Staff web (standalone Next server). The runtime env pair is required by
#    next.config.mjs, which re-evaluates at server start, not just build.
& "$Root\nssm.exe" install StoreHubWeb "$Root\web\node.exe" "server\server.js"
& "$Root\nssm.exe" set StoreHubWeb AppDirectory "$Root\web\server"
& "$Root\nssm.exe" set StoreHubWeb AppEnvironment "PORT=$WebPort" "NODE_ENV=production" "NEXT_PUBLIC_API_URL=/edge-api" "EDGE_API_UPSTREAM=http://127.0.0.1:${ApiPort}"
& "$Root\nssm.exe" set StoreHubWeb Start SERVICE_AUTO_START

Write-Host ""
Write-Host "StoreHub installed."
Write-Host "Staff on this PC and tills on the LAN connect to: http://<this-pc-ip>:$WebPort"
Write-Host "Next: enroll this Hub in Platform > Store nodes, add the node credentials"
Write-Host "to backend\.env, then run: nssm restart StoreHubAPI"
