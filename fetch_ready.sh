#!/usr/bin/env bash
# Copy the finished products from the server (ready/<SKU>/) to ./ready/ on this PC.
#   ./fetch_ready.sh          copy once
#   ./fetch_ready.sh --watch  keep copying every 60 seconds (Ctrl+C to stop)
# Only folders that are complete on the server are copied (an export is renamed into place when done).
set -euo pipefail
HOST="${COAT_HOST:-root@216.243.220.47}"
PORT="${COAT_PORT:-22}"
KEY="${COAT_KEY:-$HOME/.ssh/id_ed25519}"
REMOTE="/root/coat-flux"
SSH=(ssh -p "$PORT" -i "$KEY" -o BatchMode=yes)
cd "$(dirname "$0")"
fetch() {
  mkdir -p ready
  "${SSH[@]}" "$HOST" "cd $REMOTE && mkdir -p ready && tar -cf - --exclude='*.part' --exclude='*.old' ready" | tar -xf - -C .
  echo "$(date +%H:%M:%S) ready/: $(find ready -mindepth 1 -maxdepth 1 -type d | wc -l) product(s) on this PC"
}
if [ "${1:-}" = "--watch" ]; then while true; do fetch; sleep 60; done; else fetch; fi
