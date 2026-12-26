# StoreHub — start script for the packaged Hub.
# Run from the package root after first-time setup (see SETUP-HUB.md).
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "== StoreHub =="
& "$Root\pgsql\bin\pg_ctl.exe" -D "$Root\pgdata" -o "-p 5433" -l "$Root\pgdata\hub.log" start
Write-Host "PostgreSQL up on 5433 (internal)."
Write-Host "Run SETUP-HUB.ps1 once first if this is a fresh install."
