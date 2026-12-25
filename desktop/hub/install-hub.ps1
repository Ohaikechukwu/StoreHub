# StoreHub — Windows installer for the Hub (server) PC.
# Sets up: embedded PostgreSQL, the backend API service, and the staff web UI,
# all auto-starting on boot, bound to the store LAN.
#
# Run in an elevated PowerShell on the Hub PC:
#   Set-ExecutionPolicy Bypass -Scope Process; .\install-hub.ps1
#
# Prerequisites bundled next to this script by the release build:
#   pgsql\        portable PostgreSQL binaries (initdb/pg_ctl)
#   backend\      the FastAPI application + venv (pip install -r requirements.txt)
#   web\          the built staff web application
#   nssm.exe      service helper

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$DataDir = Join-Path $env:ProgramData "StoreHub\pgsql"
$Port = 5432
$WebPort = 3000

Write-Host "== StoreHub installer =="

# 1. Initialise the local database once.
if (-not (Test-Path (Join-Path $DataDir "PG_VERSION"))) {
  Write-Host "Initialising local database at $DataDir"
  & "$Root\pgsql\bin\initdb.exe" -D $DataDir -U storehub -E UTF8 --pwfile="$Root\.dbpw"
}

# 2. Start PostgreSQL via pg_ctl and register it as an auto-start service.
& "$Root\pgsql\bin\pg_ctl.exe" -D $DataDir -o "-p $Port" -l "$DataDir\hub.log" start
& "$Root\nssm.exe" install StoreHubDB "$Root\pgsql\bin\pg_ctl.exe" "-D $DataDir runservice -p $Port"
& "$Root\nssm.exe" set StoreHubDB AppDirectory $DataDir
& "$Root\nssm.exe" set StoreHubDB Start SERVICE_AUTO_START

# 3. Apply the schema (alembic upgrade head) and register the API + web services.
$env:DATABASE_URL = "postgresql+psycopg2://storehub@localhost:$Port/storehub"
$env:AUTO_CREATE_SCHEMA = "false"
Push-Location "$Root\backend"
& .\venv\Scripts\python.exe -m alembic upgrade head
& "$Root\nssm.exe" install StoreHubAPI "$Root\backend\venv\Scripts\python.exe" "-m uvicorn app.main:app --host 0.0.0.0 --port 8000"
& "$Root\nssm.exe" set StoreHubAPI AppDirectory "$Root\backend"
& "$Root\nssm.exe" set StoreHubAPI AppEnvironment "DATABASE_URL=$env:DATABASE_URL" "AUTO_CREATE_SCHEMA=false"
& "$Root\nssm.exe" set StoreHubAPI Start SERVICE_AUTO_START
Pop-Location

& "$Root\nssm.exe" install StoreHubWeb "$Root\web\node.exe" "$Root\web\server.js"
& "$Root\nssm.exe" set StoreHubWeb AppDirectory "$Root\web"
& "$Root\nssm.exe" set StoreHubWeb AppEnvironment "PORT=$WebPort"
& "$Root\nssm.exe" set StoreHubWeb Start SERVICE_AUTO_START

Write-Host ""
Write-Host "StoreHub installed."
Write-Host "Staff on this PC and tills on the LAN connect to: http://<this-pc-ip>:$WebPort"
Write-Host "Next: enroll this Hub in Platform > Store nodes and paste the node credentials into .env, then restart the StoreHubAPI service."
