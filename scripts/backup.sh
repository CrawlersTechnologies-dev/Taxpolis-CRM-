#!/usr/bin/env bash
# Nightly backup of the database and the private files (uploaded documents). Run from cron, for example:
#   30 2 * * *  /srv/taxpolis/backend/scripts/backup.sh >> /var/log/taxpolis-backup.log 2>&1
#
# Needs: pg_dump, tar, and (strongly advised) gpg with a public key for BACKUP_GPG_RECIPIENT so the files are encrypted before they
# leave the server. The FIELD_ENCRYPTION_KEYS value in .env is NOT in this backup on purpose: keep it somewhere else, or the SSN,
# bank and salary values in the backup can never be read.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

DEST="${BACKUP_DIR:-/var/backups/taxpolis}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-30}"
STAMP="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$DEST"
umask 077

pg_dump --format=custom --no-owner "$DATABASE_URL" > "$DEST/db-$STAMP.dump"
tar -czf "$DEST/files-$STAMP.tar.gz" -C "$(dirname "${PRIVATE_FILES_DIR:-private_files}")" "$(basename "${PRIVATE_FILES_DIR:-private_files}")"

if [ -n "${BACKUP_GPG_RECIPIENT:-}" ]; then
  for f in "$DEST/db-$STAMP.dump" "$DEST/files-$STAMP.tar.gz"; do
    gpg --batch --yes --trust-model always --encrypt --recipient "$BACKUP_GPG_RECIPIENT" "$f" && rm "$f"
  done
else
  echo "WARNING: BACKUP_GPG_RECIPIENT is not set, so these backups are NOT encrypted." >&2
fi

find "$DEST" -type f -mtime +"$KEEP_DAYS" -delete
echo "Backup $STAMP finished."
# Copy $DEST to a second place (another server or cloud storage) so one failure cannot lose everything.
