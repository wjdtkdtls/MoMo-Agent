#!/usr/bin/env bash
# Install a Caddy binary (with optional DNS-01 provider modules) into /usr/local/bin/caddy
# and allow it to bind :443 as the current user.
#
# Example (Cloudflare):
#   Scripts/linux-port/install-caddy-dns.sh github.com/caddy-dns/cloudflare
# Example (multiple providers):
#   Scripts/linux-port/install-caddy-dns.sh github.com/caddy-dns/cloudflare github.com/caddy-dns/route53
set -euo pipefail
[ $# -gt 0 ] || { echo "usage: $0 <go-module> [<go-module>...]" >&2; exit 2; }
case "$(uname -m)" in
  x86_64|amd64) ARCH=amd64 ;;
  aarch64|arm64) ARCH=arm64 ;;
  *) echo "unsupported arch: $(uname -m)" >&2; exit 1 ;;
esac
query="os=linux&arch=$ARCH"
for plugin in "$@"; do
  encoded="$(python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$plugin")"
  query="$query&p=$encoded"
done
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
curl -fsSL -m 180 -o "$tmp" "https://caddyserver.com/api/download?$query"
chmod 755 "$tmp"
"$tmp" version
sudo -n install -m 755 "$tmp" /usr/local/bin/caddy
sudo -n setcap 'cap_net_bind_service=+ep' /usr/local/bin/caddy
echo "Installed /usr/local/bin/caddy with modules:"
caddy list-modules | grep '^dns.providers' || true
