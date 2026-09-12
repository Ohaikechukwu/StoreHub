#!/usr/bin/env bash
set -euo pipefail

: "${BACKUP_FILE:?Set BACKUP_FILE to a custom-format pg_dump file or encrypted .dump.gpg file}"

archive="$BACKUP_FILE"
temporary_archive=""
cleanup() {
  if [[ -n "$temporary_archive" ]]; then
    rm -f "$temporary_archive"
  fi
}
trap cleanup EXIT

# Encrypted production dumps must be decrypted before pg_restore can inspect
# the custom archive. The secret key belongs on the separate recovery host,
# never on the production database host.
if [[ "$BACKUP_FILE" == *.gpg ]]; then
  temporary_archive="$(mktemp "${TMPDIR:-/tmp}/superstore-backup.XXXXXX.dump")"
  gpg --batch --yes --decrypt --output "$temporary_archive" "$BACKUP_FILE"
  archive="$temporary_archive"
fi

pg_restore --list "$archive" >/dev/null
echo "Backup archive is readable: $BACKUP_FILE"
