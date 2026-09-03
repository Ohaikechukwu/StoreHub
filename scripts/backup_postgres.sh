#!/usr/bin/env bash
set -euo pipefail

: "${DATABASE_HOST:=localhost}"
: "${DATABASE_PORT:=5432}"
: "${DATABASE_NAME:=superstore}"
: "${DATABASE_USER:=superstore}"
: "${BACKUP_DIRECTORY:=./backups}"

mkdir -p "$BACKUP_DIRECTORY"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
output="$BACKUP_DIRECTORY/${DATABASE_NAME}_${timestamp}.dump"

pg_dump --format=custom --no-owner --no-privileges \
  --host "$DATABASE_HOST" --port "$DATABASE_PORT" \
  --username "$DATABASE_USER" --file "$output" "$DATABASE_NAME"

echo "Created PostgreSQL backup: $output"
