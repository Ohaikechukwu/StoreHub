#!/usr/bin/env bash
set -euo pipefail

: "${BACKUP_FILE:?Set BACKUP_FILE to a custom-format pg_dump file}"
pg_restore --list "$BACKUP_FILE" >/dev/null
echo "Backup archive is readable: $BACKUP_FILE"
