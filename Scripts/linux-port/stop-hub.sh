#!/usr/bin/env bash
# Stop only processes started by start-hub.sh (PID files in <data>/runtime/linux-port).
set -euo pipefail
DATA_DIR="${MOMO_DATA_DIR:-$HOME/workspace/momo-data}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
LOG_DIR="$DATA_DIR/runtime/linux-port"
mkdir -p "$LOG_DIR"
touch "$LOG_DIR/stopping"

for name in caddy speech access gateway; do
  file="$LOG_DIR/$name.pid"
  [ -f "$file" ] || continue
  pid="$(cat "$file")"
  if kill -0 "$pid" 2>/dev/null; then
    kill "$pid"
    for _ in $(seq 1 30); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.5
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -9 "$pid" 2>/dev/null || true
      echo "killed $name (pid $pid)"
    else
      echo "stopped $name (pid $pid)"
    fi
  fi
  rm -f "$file"
done
