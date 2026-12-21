#!/usr/bin/env bash
# Sync code between this PC and the GPU server (Git Bash on Windows has no rsync).
#   ./sync.sh push   - send code, prompts and ./input to the server (never deletes there)
#   ./sync.sh pull   - copy ./output back from the server (results, JSON, review.html)
set -euo pipefail
HOST="${COAT_HOST:-root@216.243.220.47}"
PORT="${COAT_PORT:-22}"
KEY="${COAT_KEY:-$HOME/.ssh/id_ed25519}"
REMOTE="/root/coat-flux"
SSH=(ssh -p "$PORT" -i "$KEY" -o BatchMode=yes)
cd "$(dirname "$0")"

case "${1:-}" in
  push)
    items=(*.py *.sh *.md *.html *.json prompts tests input prepared app config)
    existing=(); for i in "${items[@]}"; do [ -e "$i" ] && existing+=("$i"); done
    tar -cf - "${existing[@]}" | "${SSH[@]}" "$HOST" "mkdir -p $REMOTE && tar -xf - -C $REMOTE"
    echo "pushed: ${existing[*]}"
    ;;
  pull)
    mkdir -p output
    "${SSH[@]}" "$HOST" "cd $REMOTE && mkdir -p output && mkdir -p ready && tar -cf - --exclude='*.part' --exclude='*.old' output ready prepared requirements.lock models/downloaded.json" | tar -xf - -C .
    echo "pulled output/ ($(find output -type f | wc -l) files)"
    ;;
  *) echo "usage: $0 push|pull"; exit 1 ;;
esac
