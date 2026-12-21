#!/usr/bin/env bash
# Send product folders from this PC to the server's inbox.
#   ./send_to_inbox.sh clothes path/to/SKU1 path/to/SKU2 ...
#   ./send_to_inbox.sh general path/to/folder_of_SKU_folders/*
# Each folder is one product; its name is the SKU. It is uploaded into a hidden folder first and renamed
# when complete, and the server starts it once it has not changed for 60 seconds. Your folders on this
# PC are only read, never changed. A SKU that is already finished on the server is never overwritten.
set -euo pipefail
HOST="${COAT_HOST:-root@216.243.220.47}"
PORT="${COAT_PORT:-22}"
KEY="${COAT_KEY:-$HOME/.ssh/id_ed25519}"
REMOTE="/root/coat-flux/inbox"
SSH=(ssh -p "$PORT" -i "$KEY" -o BatchMode=yes)

type="${1:-}"; shift || true
if [[ "$type" != "clothes" && "$type" != "general" ]] || [ $# -eq 0 ]; then
  echo "usage: $0 clothes|general <product folder> [more folders...]"; exit 1
fi
sent=0
for dir in "$@"; do
  dir="${dir%/}"
  if [ ! -d "$dir" ]; then echo "skip: $dir is not a folder"; continue; fi
  sku="$(basename "$dir")"
  if [[ ! "$sku" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "skip: '$sku' - use only letters, digits, dot, dash and underscore in the folder (SKU) name"; continue
  fi
  n=$(find "$dir" -type f ! -name '.*' | wc -l)
  if [ "$n" -eq 0 ]; then echo "skip: $sku has no files"; continue; fi
  tmp=".incoming-$sku-$$"
  if ! tar -C "$(dirname "$dir")" -cf - --exclude='.*' "$sku" | "${SSH[@]}" "$HOST" "
      set -e; mkdir -p $REMOTE/$type/$tmp
      tar -xf - -C $REMOTE/$type/$tmp
      if [ -e $REMOTE/$type/$sku ]; then rm -rf $REMOTE/$type/$tmp; echo 'still waiting in the inbox: not sent again' >&2; exit 3; fi
      mv $REMOTE/$type/$tmp/$sku $REMOTE/$type/$sku && rmdir $REMOTE/$type/$tmp"; then
    echo "NOT sent: $type/$sku (a folder with this SKU is still waiting in the inbox, or the upload failed)"
    continue
  fi
  echo "sent: $type/$sku ($n files)"
  sent=$((sent + 1))
done
echo "$sent folder(s) sent. Each starts on the server after 60 seconds without changes."
