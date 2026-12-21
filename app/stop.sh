#!/usr/bin/env bash
# Stop the web app. Queued and running images stay in the database and resume on the next start.
for s in coat-web coat-worker; do
  if tmux has-session -t "$s" 2>/dev/null; then tmux kill-session -t "$s"; echo "stopped $s"; else echo "$s not running"; fi
done
