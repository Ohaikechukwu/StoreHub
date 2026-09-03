#!/usr/bin/env bash
set -euo pipefail

: "${DATABASE_HOST:=localhost}"
: "${DATABASE_PORT:=5432}"
: "${DATABASE_NAME:=superstore}"
: "${DATABASE_USER:=superstore}"
: "${BACKUP_FILE:?Set BACKUP_FILE to a custom-format pg_dump file}"

if [[ "${CONFIRM_RESTORE:-}" != "YES" ]]; then
  echo "Restore replaces the target database. Set CONFIRM_RESTORE=YES to continue." >&2
  exit 2
fi

# Encrypted backups (from backup_postgres.sh) are streamed through GPG;
# legacy plaintext dumps are restored directly.
if [[ "$BACKUP_FILE" == *.gpg ]]; then
  pg_restore --clean --if-exists --no-owner --no-privileges \
    --host "$DATABASE_HOST" --port "$DATABASE_PORT" \
    --username "$DATABASE_USER" --dbname "$DATABASE_NAME" \
    < <(gpg --batch --decrypt "$BACKUP_FILE")
else
  pg_restore --clean --if-exists --no-owner --no-privileges \
    --host "$DATABASE_HOST" --port "$DATABASE_PORT" \
    --username "$DATABASE_USER" --dbname "$DATABASE_NAME" "$BACKUP_FILE"
fi

echo "Restored PostgreSQL backup: $BACKUP_FILE"
