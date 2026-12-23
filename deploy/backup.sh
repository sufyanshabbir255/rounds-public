#!/usr/bin/env bash
# Nightly backup. Install as: /etc/cron.daily/rounds-backup (chmod +x)
#
# Years of trainee history live in one file. Use sqlite3 .backup, NOT cp — the
# database runs in WAL mode, so a plain copy taken mid-write is inconsistent
# and you will not find out until you try to restore it.
set -euo pipefail

DB=/var/lib/rounds/rounds.db
BUCKET="${ROUNDS_BACKUP_BUCKET:?set ROUNDS_BACKUP_BUCKET, e.g. s3://itc-rounds-backups}"
STAMP=$(date -u +%FT%H%M%SZ)
OUT="/tmp/rounds-${STAMP}.db"

sqlite3 "$DB" ".backup '$OUT'"
sqlite3 "$OUT" "PRAGMA integrity_check;" | grep -qx ok || {
    echo "backup failed integrity_check — not uploading" >&2; rm -f "$OUT"; exit 1; }

gzip -9 "$OUT"
aws s3 cp "${OUT}.gz" "${BUCKET}/rounds-${STAMP}.db.gz"
rm -f "${OUT}.gz"
echo "backed up ${STAMP}"
