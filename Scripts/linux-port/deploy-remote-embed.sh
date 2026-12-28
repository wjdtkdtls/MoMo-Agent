#!/usr/bin/env bash
# Deploy the CAM++ speaker embedding HTTP service to cmp170hx (10.8.1.70)
# and install/restart the systemd unit momo-embed.service.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${MOMO_DATA_DIR:-$HOME/workspace/momo-data}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
REMOTE="${MOMO_EMBED_HOST:-wjdtkdtls@10.8.1.70}"
SSH_KEY="${MOMO_EMBED_SSH_KEY:-$HOME/.ssh/id_ed25519_cmp170hx}"
REMOTE_DIR="${MOMO_EMBED_REMOTE_DIR:-/home/wjdtkdtls/momo-embed}"
HEALTH_URL="${MOMO_EMBED_HEALTH_URL:-http://10.8.1.70:12302/health}"
TOKEN="${MOMO_EMBED_TOKEN:-$(cat "$DATA_DIR/api-key")}"
SSH=(ssh -i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=8 "$REMOTE")

"${SSH[@]}" "mkdir -p '$REMOTE_DIR/models'"
"${SSH[@]}" "cat > '$REMOTE_DIR/embed_server.py'" < "$REPO/Scripts/linux-port/remote_embed_server.py"
"${SSH[@]}" "cat > '$REMOTE_DIR/momo-embed.service'" < "$REPO/Scripts/linux-port/momo-embed.service"
printf 'MOMO_EMBED_TOKEN=%s\n' "$TOKEN" | "${SSH[@]}" "umask 077; cat > '$REMOTE_DIR/embed.env'"

"${SSH[@]}" "bash -s -- '$REMOTE_DIR'" <<'REMOTE_SH'
set -euo pipefail
DIR="$1"
cd "$DIR"
if [ ! -x "$DIR/venv/bin/python" ]; then
  python3 -m venv "$DIR/venv"
fi
if ! "$DIR/venv/bin/python" -c 'import sherpa_onnx' >/dev/null 2>&1; then
  "$DIR/venv/bin/pip" install -q 'sherpa-onnx==2.0.4'
fi
MODEL="$DIR/models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
MODEL_SHA256="e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25"
if [ ! -s "$MODEL" ] || [ "$(sha256sum "$MODEL" | awk '{print $1}')" != "$MODEL_SHA256" ]; then
  curl -fsSL --retry 3 -o "$MODEL.partial" \
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
  echo "$MODEL_SHA256  $MODEL.partial" | sha256sum -c -
  mv "$MODEL.partial" "$MODEL"
fi
chmod 644 "$MODEL"
sudo -n cp "$DIR/momo-embed.service" /etc/systemd/system/momo-embed.service
sudo -n systemctl daemon-reload
sudo -n systemctl enable momo-embed.service >/dev/null
sudo -n systemctl restart momo-embed.service
REMOTE_SH

for _ in $(seq 1 40); do
  if curl -fsS -m 2 "$HEALTH_URL" >/dev/null 2>&1; then break; fi
  sleep 0.5
done
echo "Remote embed health:"
curl -fsS -m 3 "$HEALTH_URL"
echo
"${SSH[@]}" "systemctl is-active momo-embed.service; sudo -n ufw status | head -2; ss -ltn | grep ':12302 ' || true"
