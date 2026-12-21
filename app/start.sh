#!/usr/bin/env bash
# Start the web app on the server: one GPU worker + the web server, each in tmux.
# The web server listens on 127.0.0.1:7860 only (reach it through an SSH tunnel).
set -euo pipefail
cd "$(dirname "$0")/.."
PY="$PWD/.venv312/bin/python"
mkdir -p logs
if ! tmux has-session -t coat-worker 2>/dev/null; then
  tmux new-session -d -s coat-worker "$PY -m app.worker 2>&1 | tee -a logs/worker.log"
  echo "worker started (tmux session coat-worker, log logs/worker.log)"
else echo "worker already running"; fi
if ! tmux has-session -t coat-web 2>/dev/null; then
  tmux new-session -d -s coat-web "$PY -m uvicorn app.server:app --host 127.0.0.1 --port 7860 2>&1 | tee -a logs/web.log"
  echo "web server started on 127.0.0.1:7860 (tmux session coat-web, log logs/web.log)"
else echo "web server already running"; fi
