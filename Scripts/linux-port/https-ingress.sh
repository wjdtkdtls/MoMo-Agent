#!/usr/bin/env bash
# HTTPS ingress for the WireGuard VPN path (no Tailscale): Caddy on the hub LAN IP
# terminates TLS for one public domain and proxies to Access on 127.0.0.1:<P+2>.
#
# Usage:
#   MOMO_DOMAIN=hub.example.com MOMO_TLS_CERT=/path/fullchain.pem MOMO_TLS_KEY=/path/privkey.pem \
#     Scripts/linux-port/https-ingress.sh up
#   MOMO_DOMAIN=hub.example.com MOMO_CADDY_DNS='cloudflare {env.CF_API_TOKEN}' \
#     Scripts/linux-port/https-ingress.sh up          # Caddy built with the DNS provider module
#   MOMO_DOMAIN=momo.test MOMO_SELF_SIGNED=1 Scripts/linux-port/https-ingress.sh up   # local curl only
#   Scripts/linux-port/https-ingress.sh down|status
#
# DNS-01 Caddyfile examples for MOMO_CADDY_DNS:
#   cloudflare {env.CF_API_TOKEN}
#   route53 {env.AWS_ACCESS_KEY_ID} {env.AWS_SECRET_ACCESS_KEY} ...
# Build/download a Caddy that includes the module (or see Scripts/linux-port/install-caddy-dns.sh).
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
DOMAIN="${MOMO_DOMAIN:-}"
BIND="${MOMO_BIND:-10.8.1.69}"
HTTPS_PORT="${MOMO_HTTPS_PORT:-443}"
ACTION="${1:-up}"

read -r PORT < <(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["port"])' "$DATA_DIR/connection.json")
ACCESS_PORT=$((PORT + 2))
CONTROL_PORT=$((PORT + 3))
KEY="$(cat "$DATA_DIR/api-key")"
CADDY="${MOMO_CADDY_BIN:-$(command -v caddy || true)}"

endpoint() {
  if [ "$HTTPS_PORT" = "443" ]; then
    printf 'https://%s' "$DOMAIN"
  else
    printf 'https://%s:%s' "$DOMAIN" "$HTTPS_PORT"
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
  [ -n "$DOMAIN" ] && echo "endpoint=$(endpoint)"
  ss -ltn 2>/dev/null | grep ":$HTTPS_PORT " || true
  exit 0
fi

[ "$ACTION" = "up" ] || { echo "usage: $0 up|down|status" >&2; exit 2; }
[ -n "$DOMAIN" ] || { echo "MOMO_DOMAIN is required" >&2; exit 1; }
[ -n "$CADDY" ] || { echo "caddy not found; run Scripts/linux-port/install-caddy-dns.sh" >&2; exit 1; }
mkdir -p "$TLS_DIR"

CERT="${MOMO_TLS_CERT:-}"
KEYFILE="${MOMO_TLS_KEY:-}"
CADDY_DNS="${MOMO_CADDY_DNS:-}"
CA_FILE="${MOMO_CA_FILE:-}"

if [ -n "$CADDY_DNS" ]; then
  provider="${CADDY_DNS%% *}"
  if ! "$CADDY" list-modules 2>/dev/null | grep -qx "dns.providers.$provider"; then
    echo "Caddy at $CADDY lacks dns.providers.$provider; install a custom Caddy build" >&2
    exit 1
  fi
elif [ -n "$CERT" ] && [ -n "$KEYFILE" ]; then
  if [ ! -r "$CERT" ] || [ ! -r "$KEYFILE" ]; then
    echo "Cannot read MOMO_TLS_CERT/MOMO_TLS_KEY; run as a user that can read them or copy them to $TLS_DIR" >&2
    exit 1
  fi
elif [ "${MOMO_SELF_SIGNED:-0}" = "1" ]; then
  CERT="$TLS_DIR/selfsigned.crt"
  KEYFILE="$TLS_DIR/selfsigned.key"
  CA_FILE="$TLS_DIR/selfsigned-ca.crt"
  if ! openssl x509 -in "$CERT" -noout -checkend 86400 >/dev/null 2>&1 \
     || ! openssl x509 -in "$CERT" -noout -ext subjectAltName 2>/dev/null | grep -q "DNS:$DOMAIN"; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 60 \
      -subj "/CN=MoMo Local Test CA" -addext "basicConstraints=critical,CA:TRUE" \
      -addext "keyUsage=critical,keyCertSign,cRLSign" \
      -keyout "$TLS_DIR/selfsigned-ca.key" -out "$CA_FILE" >/dev/null 2>&1
    cat >"$TLS_DIR/server.cnf" <<EOF
[req]
distinguished_name=dn
req_extensions=req_ext
prompt=no
[dn]
CN=$DOMAIN
[req_ext]
subjectAltName=DNS:$DOMAIN
extendedKeyUsage=serverAuth
keyUsage=critical,digitalSignature,keyEncipherment
EOF
    openssl req -new -newkey rsa:2048 -nodes -keyout "$KEYFILE" -out "$TLS_DIR/server.csr" \
      -config "$TLS_DIR/server.cnf" >/dev/null 2>&1
    openssl x509 -req -in "$TLS_DIR/server.csr" -CA "$CA_FILE" -CAkey "$TLS_DIR/selfsigned-ca.key" \
      -CAcreateserial -days 60 -out "$CERT" -extensions req_ext -extfile "$TLS_DIR/server.cnf" >/dev/null 2>&1
    chmod 600 "$TLS_DIR"/*.key
    echo "Generated self-signed test certificate for $DOMAIN (CA: $CA_FILE)"
  fi
else
  echo "Set MOMO_TLS_CERT+MOMO_TLS_KEY, MOMO_CADDY_DNS, or MOMO_SELF_SIGNED=1" >&2
  exit 1
fi

if ! getent ahostsv4 "$DOMAIN" | awk '{print $1}' | grep -qx "$BIND"; then
  echo "warning: $DOMAIN does not resolve to $BIND on this host; add it to hEX DNS static or /etc/hosts" >&2
fi

PORT_SUFFIX=""
[ "$HTTPS_PORT" = "443" ] || PORT_SUFFIX=":$HTTPS_PORT"
{
  printf '{\n\tadmin off\n\tauto_https disable_redirects\n\tpersist_config off\n}\n'
  printf 'https://%s%s {\n\tbind %s\n' "$DOMAIN" "$PORT_SUFFIX" "$BIND"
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
for _ in $(seq 1 40); do
  if curl -fsS -m 3 "${CURL_TLS[@]}" --resolve "$DOMAIN:$HTTPS_PORT:$BIND" \
      "$(endpoint)/pair/identity" >/dev/null 2>&1; then break; fi
  sleep 0.5
done
if ! curl -fsS -m 3 "${CURL_TLS[@]}" --resolve "$DOMAIN:$HTTPS_PORT:$BIND" \
    "$(endpoint)/pair/identity" >/dev/null 2>&1; then
  echo "HTTPS proxy did not answer at $(endpoint); see $LOGFILE" >&2
  tail -20 "$LOGFILE" >&2 || true
  exit 1
fi
echo "HTTPS proxy is up at $(endpoint) -> 127.0.0.1:$ACCESS_PORT"

# ufw: only the reverse proxy port is exposed to VPN/LAN; Access itself stays on loopback.
if command -v ufw >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
  sudo -n ufw allow from "${MOMO_VPN_CIDR:-10.32.0.0/24}" to any port "$HTTPS_PORT" proto tcp \
    comment 'MoMo hub HTTPS (WireGuard VPN)' >/dev/null 2>&1 || true
  sudo -n ufw allow from "${MOMO_LAN_CIDR:-10.8.1.0/24}" to any port "$HTTPS_PORT" proto tcp \
    comment 'MoMo hub HTTPS (LAN)' >/dev/null 2>&1 || true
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
    echo "warning: Access tunnel state is '$state' (probe needs local DNS for $DOMAIN and a trusted cert)" >&2
    echo "         for self-signed tests, trust $CA_FILE on this host and restart Access" >&2
  fi
else
  echo "Access control is not running; start the hub, then run this script again" >&2
fi

echo "Create a phone invitation with: Scripts/linux-port/invite.py --qr /tmp/momo-pair.png --wait 300"
