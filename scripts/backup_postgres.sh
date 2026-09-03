#!/usr/bin/env bash
# Encrypted PostgreSQL backup with retention.
#
# The database contains patient PII and clinical records, so dumps are never
# written to disk in plaintext: pg_dump streams straight into GPG encryption.
# Restore uses scripts/restore_postgres.sh, which decrypts with the recipient
# key. KEEP THE PRIVATE KEY OFF THIS HOST (password manager / offline media) —
# an encrypted backup next to its own private key is not a backup.
#
# Required once:
#   gpg --batch --passphrase '' --quick-generate-key "Superstore Backup <you@example.com>" default default never
#   gpg --armor --export "you@example.com" > backup-public.asc   # store safely
#
# Schedule (host cron, daily 02:17):
#   17 2 * * * /home/ikechukwu/superstore-health-suite/scripts/backup_postgres.sh
set -euo pipefail

: "${DATABASE_HOST:=localhost}"
: "${DATABASE_PORT:=5433}"
: "${DATABASE_NAME:=superstore}"
: "${DATABASE_USER:=superstore}"
: "${BACKUP_DIRECTORY:=./backups}"
: "${POSTGRES_CONTAINER:=superstore-health-suite-postgres-1}"
# GPG recipient (email or key id). Required — refuse to run unencrypted.
: "${BACKUP_GPG_RECIPIENT:?set BACKUP_GPG_RECIPIENT to the backup key identity}"
: "${RETENTION_DAYS:=14}"

mkdir -p "$BACKUP_DIRECTORY"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
output="$BACKUP_DIRECTORY/${DATABASE_NAME}_${timestamp}.dump.gpg"
tmp_output="${output}.partial"

cleanup() { rm -f "$tmp_output"; }
trap cleanup EXIT

# Dump with the server's own pg_dump (inside its container): pg_dump is
# version-sensitive, and a host client from another project silently writes
# custom-format dumps the server's pg_restore may reject. Stream to the host
# and encrypt in flight — nothing unencrypted touches disk.
if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$POSTGRES_CONTAINER"; then
  docker exec "$POSTGRES_CONTAINER" pg_dump --format=custom --no-owner --no-privileges \
    --username "$DATABASE_USER" "$DATABASE_NAME" \
    | gpg --batch --yes --trust-model always --encrypt --recipient "$BACKUP_GPG_RECIPIENT" \
          --output "$tmp_output"
else
  pg_dump --format=custom --no-owner --no-privileges \
    --host "$DATABASE_HOST" --port "$DATABASE_PORT" \
    --username "$DATABASE_USER" "$DATABASE_NAME" \
    | gpg --batch --yes --trust-model always --encrypt --recipient "$BACKUP_GPG_RECIPIENT" \
          --output "$tmp_output"
fi

# Integrity marker: an empty/truncated stream means gpg still produced a file,
# so verify decryptability and size before calling it a backup.
if [[ ! -s "$tmp_output" ]] || ! gpg --batch --list-packets "$tmp_output" >/dev/null 2>&1; then
  echo "Backup verification failed; removing $tmp_output" >&2
  exit 1
fi
mv "$tmp_output" "$output"

# Retention: keep the newest N daily encrypted dumps.
ls -1t "$BACKUP_DIRECTORY"/${DATABASE_NAME}_*.dump.gpg 2>/dev/null \
  | tail -n +$((RETENTION_DAYS + 1)) | xargs -r rm -f

echo "Created encrypted PostgreSQL backup: $output"
