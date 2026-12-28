#!/usr/bin/env bash
# Install/enable the systemd --user unit for the MoMo Linux hub.
# Usage: Scripts/linux-port/install-systemd-user.sh [--now]
# --now stops any manually started hub and starts the systemd unit.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="$UNIT_DIR/momo-hub.service"
mkdir -p "$UNIT_DIR"
sed "s#/home/wjdtkdtls/workspace/momo-agent#$REPO#g" \
  "$REPO/Scripts/linux-port/momo-hub.service" > "$UNIT"
chmod 644 "$UNIT"
systemctl --user daemon-reload
systemctl --user enable momo-hub.service
if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || true)" != "yes" ]; then
  loginctl enable-linger "$USER" 2>/dev/null || sudo -n loginctl enable-linger "$USER"
fi
if [ "${1:-}" = "--now" ]; then
  systemctl --user stop momo-hub.service >/dev/null 2>&1 || true
  "$REPO/Scripts/linux-port/stop-hub.sh" >/dev/null 2>&1 || true
  systemctl --user start momo-hub.service
fi
systemctl --user is-enabled momo-hub.service || true
systemctl --user is-active momo-hub.service || true
echo "Unit installed: $UNIT"
echo "Linger: $(loginctl show-user "$USER" -p Linger 2>/dev/null || true)"
