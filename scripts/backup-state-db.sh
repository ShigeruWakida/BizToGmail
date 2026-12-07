#!/usr/bin/env bash
# Daily consistent SQLite backup (state.db holds the dedup memory). Keeps 14 days.
set -euo pipefail
DB="${BIZTOGMAIL_DB:-/opt/biztogmail/state.db}"
DEST="${BIZTOGMAIL_BACKUP_DIR:-/var/backups/biztogmail}"
OUT="$DEST/state-$(date +%Y%m%d-%H%M%S).db"
sqlite3 "$DB" ".backup '$OUT'"
sqlite3 "$OUT" "PRAGMA integrity_check;" | grep -qx ok
find "$DEST" -name 'state-*.db' -mtime +14 -delete
echo "backup ok: $OUT"
