#!/usr/bin/env bash
# Start the MoMo Linux hub: Python gateway (API + context), Access server, and the BuzzASR speech bridge.
# See docs/linux-port/linux-runtime.md. Existing healthy processes are left alone.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${MOMO_DATA_DIR:-$HOME/workspace/momo-data}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
BUZZ_URL="${BUZZASR_URL:-http://10.8.1.70:12301/v1/transcribe}"
START_SPEECH="${MOMO_START_SPEECH:-1}"
PY="$DATA_DIR/runtime/venv/bin/python"
LOG_DIR="$DATA_DIR/runtime/linux-port"

if [ ! -f "$DATA_DIR/connection.json" ] || [ ! -x "$PY" ]; then
  echo "MoMo data dir is not prepared: $DATA_DIR" >&2
  echo "Run: uv run --no-project --python 3.14 Apps/MacApp/Runtime/momo_agent.py init --data-dir \"$DATA_DIR\"" >&2
  echo "then: uv run --no-project --python 3.14 Apps/MacApp/Runtime/momo_agent.py prepare --data-dir \"$DATA_DIR\"" >&2
  exit 1
fi

read -r PORT DATA_PORT < <(python3 -c 'import json,sys; c=json.load(open(sys.argv[1])); print(c["port"], c["data_url"].rsplit(":",1)[1])' "$DATA_DIR/connection.json")
CONTROL_PORT=$((PORT + 3))
SPEECH_PORT=$((PORT + 4))
KEY="$(cat "$DATA_DIR/api-key")"
mkdir -p "$LOG_DIR"
rm -f "$LOG_DIR/stopping"

wait_for() {
  local name="$1" url="$2" header="${3:-}" tries="${4:-60}"
  for _ in $(seq 1 "$tries"); do
    if curl -fsS -m 2 ${header:+-H "$header"} "$url" >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  echo "Timed out waiting for $name at $url" >&2
  return 1
}

if curl -fsS -m 2 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
  echo "gateway already healthy on :$PORT"
else
  nohup "$PY" "$REPO/Apps/MacApp/Runtime/momo_agent.py" serve --data-dir "$DATA_DIR" >"$LOG_DIR/gateway.log" 2>&1 &
  echo $! >"$LOG_DIR/gateway.pid"
  wait_for gateway "http://127.0.0.1:$PORT/health"
  echo "gateway started on :$PORT (pid $(cat "$LOG_DIR/gateway.pid"))"
fi

if curl -fsS -m 2 -H "Authorization: Bearer $KEY" "http://127.0.0.1:$CONTROL_PORT/status" >/dev/null 2>&1; then
  echo "access server already healthy on :$((PORT + 2))/:$CONTROL_PORT"
else
  nohup "$PY" "$REPO/Apps/MacApp/Access/access_server.py" --data-dir "$DATA_DIR" >"$LOG_DIR/access.log" 2>&1 &
  echo $! >"$LOG_DIR/access.pid"
  wait_for "access server" "http://127.0.0.1:$CONTROL_PORT/status" "Authorization: Bearer $KEY"
  echo "access server started on :$((PORT + 2)) / control :$CONTROL_PORT"
fi

if [ "$START_SPEECH" = "1" ]; then
  if curl -fsS -m 2 "http://127.0.0.1:$SPEECH_PORT/internal/v1/health" >/dev/null 2>&1; then
    echo "speech bridge already healthy on :$SPEECH_PORT"
  else
    nohup "$PY" "$REPO/Scripts/linux-port/speech_bridge_buzz.py" --data-dir "$DATA_DIR" --port "$SPEECH_PORT" --buzz-url "$BUZZ_URL" >"$LOG_DIR/speech.log" 2>&1 &
    echo $! >"$LOG_DIR/speech.pid"
    wait_for "speech bridge" "http://127.0.0.1:$SPEECH_PORT/internal/v1/health"
    echo "speech bridge started on :$SPEECH_PORT (BuzzASR $BUZZ_URL)"
  fi
fi

if [ "${MOMO_START_HTTPS:-1}" = "1" ] && [ -f "$LOG_DIR/Caddyfile" ] \
   && [ -f "$DATA_DIR/access/provider.json" ] \
   && python3 -c 'import json,sys; p=json.load(open(sys.argv[1])); sys.exit(0 if p.get("provider")=="external" and p.get("enabled") is True else 1)' \
      "$DATA_DIR/access/provider.json"; then
  if [ -f "${MOMO_CADDY_ENV_FILE:-$LOG_DIR/caddy.env}" ]; then
    set -a
    # shellcheck disable=SC1090
    . "${MOMO_CADDY_ENV_FILE:-$LOG_DIR/caddy.env}"
    set +a
  fi
  CADDY="${MOMO_CADDY_BIN:-$(command -v caddy || true)}"
  if [ -n "$CADDY" ] && { [ ! -f "$LOG_DIR/caddy.pid" ] || ! kill -0 "$(cat "$LOG_DIR/caddy.pid")" 2>/dev/null; }; then
    nohup "$CADDY" run --config "$LOG_DIR/Caddyfile" --adapter caddyfile >>"$LOG_DIR/caddy.log" 2>&1 &
    echo $! >"$LOG_DIR/caddy.pid"
    echo "HTTPS ingress started from $LOG_DIR/Caddyfile"
  fi
fi

echo
echo "gateway API      http://127.0.0.1:$PORT (api-key in $DATA_DIR/api-key)"
echo "context/data API http://127.0.0.1:$DATA_PORT"
echo "Access public    http://127.0.0.1:$((PORT + 2))"
echo "Access control   http://127.0.0.1:$CONTROL_PORT"
echo "speech bridge    http://127.0.0.1:$SPEECH_PORT"
echo "logs             $LOG_DIR"
echo
echo "Next: create a QR invite with Scripts/linux-port/invite.py"

if [ "${MOMO_HUB_SUPERVISE:-0}" = "1" ]; then
  monitor_names=(gateway access)
  [ "$START_SPEECH" = "1" ] && monitor_names+=(speech)
  [ -f "$LOG_DIR/caddy.pid" ] && monitor_names+=(caddy)
  trap 'exit 0' TERM INT
  echo "Supervising: ${monitor_names[*]}"
  while true; do
    sleep 5 &
    wait $! || true
    if [ -f "$LOG_DIR/stopping" ]; then
      echo "Stop requested via stop-hub.sh"
      exit 0
    fi
    for name in "${monitor_names[@]}"; do
      file="$LOG_DIR/$name.pid"
      pid="$(cat "$file" 2>/dev/null || true)"
      if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
        echo "supervised process '$name' exited; letting systemd restart the hub" >&2
        exit 1
      fi
    done
  done
fi
