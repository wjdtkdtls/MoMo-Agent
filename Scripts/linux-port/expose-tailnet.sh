#!/usr/bin/env bash
# Expose the Linux hub's Access port (P+2, default 8767) on the host's Tailscale IP as
# plain HTTP, and keep Access in the "embedded tailscale" state the TestFlight app expects.
# Requires: tailscale CLI logged into the same tailnet as the phone, socat, curl.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${MOMO_DATA_DIR:-$HOME/workspace/momo-data}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
KEY="$(cat "$DATA_DIR/api-key")"
read -r PORT < <(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["port"])' "$DATA_DIR/connection.json")
ACCESS_PORT=$((PORT + 2))
CONTROL_PORT=$((PORT + 3))

command -v tailscale >/dev/null || { echo "tailscale CLI not found; install and 'tailscale up' first" >&2; exit 1; }
command -v socat >/dev/null || { echo "socat not found (apt install socat)" >&2; exit 1; }
TAILNET_IP="${MOMO_TAILNET_IP:-$(tailscale ip -4 | head -1)}"
if ! printf '%s' "$TAILNET_IP" | grep -Eq '^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.'; then
  echo "Not a Tailscale 100.64.0.0/10 address: '$TAILNET_IP' (is tailscale up?)" >&2
  exit 1
fi
ENDPOINT="http://$TAILNET_IP:$ACCESS_PORT"

if ! ss -ltn | grep -q " $TAILNET_IP:$ACCESS_PORT "; then
  socat "TCP-LISTEN:$ACCESS_PORT,bind=$TAILNET_IP,reuseaddr,fork" "TCP:127.0.0.1:$ACCESS_PORT" &
  SOCAT_PID=$!
  trap 'kill "$SOCAT_PID" 2>/dev/null || true' EXIT INT TERM
  sleep 1
fi

curl -fsS -X POST -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"provider":"embedded"}' "http://127.0.0.1:$CONTROL_PORT/tunnel/configure" >/dev/null
curl -fsS -X POST -H "Authorization: Bearer $KEY" "http://127.0.0.1:$CONTROL_PORT/tunnel/start" >/dev/null
echo "Access is exposed to the tailnet at $ENDPOINT"
echo "Keep this script running (Access needs a report every 45s). Ctrl-C stops the forwarder."

while true; do
  curl -fsS -X POST -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
    -d "{\"state\":\"connected\",\"endpoint\":\"$ENDPOINT\"}" "http://127.0.0.1:$CONTROL_PORT/tunnel/embedded" >/dev/null || true
  sleep 15
done
