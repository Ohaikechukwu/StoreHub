# StoreHub — manual fallback starter. The normal setup is install-hub.ps1,
# which registers PostgreSQL, API and web as auto-start Windows services; use
# this script only when running the pieces by hand (e.g. to debug).
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "== StoreHub (manual mode) =="
& "$Root\pgsql\bin\pg_ctl.exe" -D "$env:ProgramData\StoreHub\pgsql" -o "-p 5432" -l "$env:ProgramData\StoreHub\pgsql\hub.log" start
Write-Host "PostgreSQL up on 5432. Services installed by install-hub.ps1:"
Write-Host "  nssm start StoreHubAPI   # backend on 8000 (reads backend\.env)"
Write-Host "  nssm start StoreHubWeb   # staff web on 3000"
Write-Host "Run install-hub.ps1 once first if this is a fresh install."
