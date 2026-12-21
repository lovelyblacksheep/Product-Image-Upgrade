#!/usr/bin/env bash
# Copy all web-app uploads, results, the database, the inbox (with the originals sent) and ready/ to this PC.
#   ./backup.sh            -> ./backups/app-YYYYmmdd-HHMMSS/
# The database is copied with SQLite's backup API, so it is safe while the app runs.
set -euo pipefail
HOST="${COAT_HOST:-root@216.243.220.47}"
PORT="${COAT_PORT:-22}"
KEY="${COAT_KEY:-$HOME/.ssh/id_ed25519}"
REMOTE="/root/coat-flux"
SSH=(ssh -p "$PORT" -i "$KEY" -o BatchMode=yes)
cd "$(dirname "$0")"
DEST="backups/app-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$DEST"
# The database is snapshotted with SQLite's backup API (consistent while the app runs); the live
# database files are left out of the archive. GNU tar exit code 1 only means "a file changed while
# being read" (the worker's heartbeat), which is harmless here.
"${SSH[@]}" "$HOST" "cd $REMOTE && mkdir -p inbox ready && .venv312/bin/python app/snapshot.py /tmp/coat-backup.db >&2 && \
  { tar -cf - --warning=no-file-changed --exclude='appdata/app.db*' appdata inbox ready config -C /tmp coat-backup.db; rc=\$?; rm -f /tmp/coat-backup.db; [ \$rc -le 1 ]; }" \
  | tar -xf - -C "$DEST"
mv "$DEST/coat-backup.db" "$DEST/appdata/app.db"
echo "backup saved to $DEST ($(find "$DEST" -type f | wc -l) files, $(du -sh "$DEST" | cut -f1))"
