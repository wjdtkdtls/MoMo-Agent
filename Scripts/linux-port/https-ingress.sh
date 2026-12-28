#!/usr/bin/env bash
# HTTPS ingress for the WireGuard VPN path.
# Default (no domain, no public inbound / no port forwarding): reuse the existing
# self-signed cert for 10.8.1.69 already trusted by the iPhone and the Linux store:
#   $HOME/.openclaw/workspace/baby-photos/cert.pem + key.pem
# Caddy listens on https://10.8.1.69:443 and reverse proxies to Access on 127.0.0.1:<P+2>.
# ufw allows :443 from 10.32.0.0/24 (WireGuard VPN) and 10.8.1.0/24 (LAN).
#
# Usage:
#   Scripts/linux-port/https-ingress.sh up                # reuse existing cert, Caddy https://10.8.1.69:443
#   Scripts/linux-port/https-ingress.sh down|status
#
# Optional modes (kept for later; domain is not required):
#   MOMO_HOST=hub.example.com MOMO_TLS_CERT=... MOMO_TLS_KEY=... Scripts/linux-port/https-ingress.sh up
#   MOMO_TLS_CERT=/other/cert.pem MOMO_TLS_KEY=/other/key.pem Scripts/linux-port/https-ingress.sh up
#   MOMO_HOST=hub.example.com MOMO_CADDY_DNS='duckdns {env.DUCKDNS_API_TOKEN}' \
#     Scripts/linux-port/https-ingress.sh up
# If the default existing cert is not found, make-private-ca.sh is used as a fallback.
# DNS-01 Caddyfile lines for MOMO_CADDY_DNS:
#   duckdns {env.DUCKDNS_API_TOKEN}
#   cloudflare {env.CF_API_TOKEN}
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${MOMO_DATA_DIR:-$HOME/workspace/momo-data}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
LOG_DIR="$DATA_DIR/runtime/linux-port"
TLS_DIR="$LOG_DIR/tls"
CADDYFILE="$LOG_DIR/Caddyfile"
PIDFILE="$LOG_DIR/caddy.pid"
LOGFILE="$LOG_DIR/caddy.log"
if [ -f "${MOMO_CADDY_ENV_FILE:-$LOG_DIR/caddy.env}" ]; then
  set -a
  # shellcheck disable=SC1090
  . "${MOMO_CADDY_ENV_FILE:-$LOG_DIR/caddy.env}"
  set +a
fi
BIND="${MOMO_BIND:-10.8.1.69}"
HOST="${MOMO_HOST:-${MOMO_DOMAIN:-$BIND}}"
HTTPS_PORT="${MOMO_HTTPS_PORT:-443}"
ACTION="${1:-up}"
VPN_CIDR="${MOMO_VPN_CIDR:-10.32.0.0/24}"
LAN_CIDR="${MOMO_LAN_CIDR-10.8.1.0/24}"

read -r PORT < <(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["port"])' "$DATA_DIR/connection.json")
ACCESS_PORT=$((PORT + 2))
CONTROL_PORT=$((PORT + 3))
KEY="$(cat "$DATA_DIR/api-key")"
CADDY="${MOMO_CADDY_BIN:-$(command -v caddy || true)}"
DEFAULT_CERT="${MOMO_SHARED_CERT:-$HOME/.openclaw/workspace/baby-photos/cert.pem}"
DEFAULT_KEY="${MOMO_SHARED_KEY:-$HOME/.openclaw/workspace/baby-photos/key.pem}"

is_ipv4() { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }

endpoint() {
  if [ "$HTTPS_PORT" = "443" ]; then
    printf 'https://%s' "$HOST"
  else
    printf 'https://%s:%s' "$HOST" "$HTTPS_PORT"
  fi
}

stop_caddy() {
  if [ -f "$PIDFILE" ]; then
    local pid; pid="$(cat "$PIDFILE")"
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid"
      for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
      kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PIDFILE"
  fi
}

if [ "$ACTION" = "down" ]; then
  stop_caddy
  curl -fsS -X POST -H "Authorization: Bearer $KEY" "http://127.0.0.1:$CONTROL_PORT/tunnel/stop" >/dev/null 2>&1 || true
  echo "HTTPS ingress stopped"
  exit 0
fi

if [ "$ACTION" = "status" ]; then
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "caddy running (pid $(cat "$PIDFILE")) config=$CADDYFILE"
  else
    echo "caddy not running"
  fi
  echo "endpoint=$(endpoint)"
  ss -ltnp 2>/dev/null | grep ":$HTTPS_PORT " || true
  exit 0
fi

[ "$ACTION" = "up" ] || { echo "usage: $0 up|down|status" >&2; exit 2; }
[ -n "$CADDY" ] || { echo "caddy not found; run Scripts/linux-port/install-caddy-dns.sh" >&2; exit 1; }
mkdir -p "$TLS_DIR"

CERT="${MOMO_TLS_CERT:-}"
KEYFILE="${MOMO_TLS_KEY:-}"
CADDY_DNS="${MOMO_CADDY_DNS:-}"
CA_FILE="${MOMO_CA_FILE:-}"
MODE="private"

if [ -n "$CADDY_DNS" ]; then
  MODE="dns"
  provider="${CADDY_DNS%% *}"
  if ! "$CADDY" list-modules 2>/dev/null | grep -qx "dns.providers.$provider"; then
    echo "Caddy at $CADDY lacks dns.providers.$provider; install a custom Caddy build" >&2
    exit 1
  fi
elif [ -n "$CERT" ] || [ -n "$KEYFILE" ]; then
  MODE="file"
  if [ ! -r "$CERT" ] || [ ! -r "$KEYFILE" ]; then
    echo "Set both MOMO_TLS_CERT and MOMO_TLS_KEY (readable by this user)" >&2
    exit 1
  fi
elif [ -r "$DEFAULT_CERT" ] && [ -r "$DEFAULT_KEY" ]; then
  MODE="file"
  CERT="$DEFAULT_CERT"
  KEYFILE="$DEFAULT_KEY"
else
  "$REPO/Scripts/linux-port/make-private-ca.sh"
  CERT="$TLS_DIR/server.crt"
  KEYFILE="$TLS_DIR/server.key"
  CA_FILE="$TLS_DIR/ca.crt"
fi

if ! is_ipv4 "$HOST"; then
  if ! getent ahostsv4 "$HOST" | awk '{print $1}' | grep -qx "$BIND"; then
    echo "warning: $HOST does not resolve to $BIND on this host" >&2
  fi
fi

PORT_SUFFIX=""
[ "$HTTPS_PORT" = "443" ] || PORT_SUFFIX=":$HTTPS_PORT"
{
  printf '{\n\tadmin off\n\tauto_https disable_redirects\n\tpersist_config off\n}\n'
  printf 'https://%s%s {\n\tbind %s\n' "$HOST" "$PORT_SUFFIX" "$BIND"
  if [ -n "$CADDY_DNS" ]; then
    if [ -n "${MOMO_EMAIL:-}" ]; then
      printf '\ttls %s {\n\t\tdns %s\n\t}\n' "$MOMO_EMAIL" "$CADDY_DNS"
    else
      printf '\ttls {\n\t\tdns %s\n\t}\n' "$CADDY_DNS"
    fi
  else
    printf '\ttls %s %s\n' "$CERT" "$KEYFILE"
  fi
  printf '\treverse_proxy 127.0.0.1:%s {\n\t\tflush_interval -1\n\t}\n}\n' "$ACCESS_PORT"
} >"$CADDYFILE"

"$CADDY" validate --config "$CADDYFILE" --adapter caddyfile >/dev/null
stop_caddy
nohup "$CADDY" run --config "$CADDYFILE" --adapter caddyfile >"$LOGFILE" 2>&1 &
echo $! >"$PIDFILE"

CURL_TLS=()
[ -n "$CA_FILE" ] && [ -r "$CA_FILE" ] && CURL_TLS=(--cacert "$CA_FILE")
CURL_RESOLVE=()
if ! is_ipv4 "$HOST"; then CURL_RESOLVE=(--resolve "$HOST:$HTTPS_PORT:$BIND"); fi
for _ in $(seq 1 40); do
  if curl -fsS -m 3 "${CURL_TLS[@]}" "${CURL_RESOLVE[@]}" \
      "$(endpoint)/pair/identity" >/dev/null 2>&1; then break; fi
  sleep 0.5
done
if ! curl -fsS -m 3 "${CURL_TLS[@]}" "${CURL_RESOLVE[@]}" \
    "$(endpoint)/pair/identity" >/dev/null 2>&1; then
  echo "HTTPS proxy did not answer at $(endpoint); see $LOGFILE" >&2
  tail -20 "$LOGFILE" >&2 || true
  exit 1
fi
echo "HTTPS proxy is up at $(endpoint) -> 127.0.0.1:$ACCESS_PORT"

# ufw: only the reverse proxy port is exposed, and only to WireGuard VPN (plus LAN).
if command -v ufw >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
  sudo -n ufw allow from "$VPN_CIDR" to any port "$HTTPS_PORT" proto tcp \
    comment 'MoMo hub HTTPS (WireGuard VPN)' >/dev/null 2>&1 || true
  if [ -n "$LAN_CIDR" ]; then
    sudo -n ufw allow from "$LAN_CIDR" to any port "$HTTPS_PORT" proto tcp \
      comment 'MoMo hub HTTPS (LAN)' >/dev/null 2>&1 || true
  fi
fi

# Point Access at the external HTTPS endpoint and wait for its loopback probe to succeed.
if curl -fsS -m 3 -H "Authorization: Bearer $KEY" "http://127.0.0.1:$CONTROL_PORT/status" >/dev/null 2>&1; then
  curl -fsS -X POST -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
    -d "{\"provider\":\"external\",\"endpoint\":\"$(endpoint)\"}" \
    "http://127.0.0.1:$CONTROL_PORT/tunnel/configure" >/dev/null
  curl -fsS -X POST -H "Authorization: Bearer $KEY" "http://127.0.0.1:$CONTROL_PORT/tunnel/start" >/dev/null
  state=""
  for _ in $(seq 1 40); do
    state="$(curl -fsS -m 3 -H "Authorization: Bearer $KEY" "http://127.0.0.1:$CONTROL_PORT/status" \
      | python3 -c 'import json,sys; print(json.load(sys.stdin)["tunnel"]["state"])' 2>/dev/null || true)"
    [ "$state" = "connected" ] && break
    sleep 0.5
  done
  if [ "$state" = "connected" ]; then
    echo "Access external tunnel is connected: $(endpoint)"
  else
    echo "warning: Access tunnel state is '$state'" >&2
    if [ "$MODE" = "private" ]; then
      echo "         private CA is $CA_FILE; restart Access after it is trusted:" >&2
      echo "         Scripts/linux-port/stop-hub.sh && Scripts/linux-port/start-hub.sh" >&2
    else
      echo "         check local DNS for $HOST and that its certificate is trusted" >&2
    fi
  fi
else
  echo "Access control is not running; start the hub, then run this script again" >&2
fi

if [ "$MODE" = "private" ]; then
  echo "Private CA: $CA_FILE"
  echo "iPhone profile: $TLS_DIR/momo-hub-ca.mobileconfig"
  echo "iPhone: install the profile, then Settings > General > About > Certificate Trust Settings > enable full trust."
else
  echo "TLS certificate: $CERT"
fi
echo "Create a phone invitation with: Scripts/linux-port/invite.py --qr /tmp/momo-pair.png --wait 300"
