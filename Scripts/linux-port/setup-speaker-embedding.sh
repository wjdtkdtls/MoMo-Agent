#!/usr/bin/env bash
# Install sherpa-onnx into the runtime venv and download the 192-d 3D-Speaker CAM++ ONNX model
# used by speech_bridge_buzz.py /internal/v1/embed.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${MOMO_DATA_DIR:-$HOME/workspace/momo-data}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
PY="$DATA_DIR/runtime/venv/bin/python"
MODEL_DIR="${MOMO_SPEAKER_MODEL_DIR:-$DATA_DIR/runtime/linux-port/models}"
MODEL="$MODEL_DIR/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
MODEL_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
MODEL_SHA256="e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25"
export PATH="$HOME/.local/bin:$PATH"

[ -x "$PY" ] || { echo "runtime venv not found: $PY (run momo_agent.py init/prepare first)" >&2; exit 1; }
if ! "$PY" -c 'import sherpa_onnx' >/dev/null 2>&1; then
  command -v uv >/dev/null || { echo "uv not found in PATH" >&2; exit 1; }
  uv pip install --python "$PY" "sherpa-onnx==${SHERPA_ONNX_VERSION:-2.0.4}"
else
  echo "sherpa-onnx already installed: $("$PY" -c 'import sherpa_onnx; print(sherpa_onnx.__version__ if hasattr(sherpa_onnx, "__version__") else "ok")')"
fi

mkdir -p "$MODEL_DIR"
if [ ! -s "$MODEL" ] || [ "$(sha256sum "$MODEL" | awk '{print $1}')" != "$MODEL_SHA256" ]; then
  echo "Downloading CAM++ speaker embedding model..."
  curl -fsSL --retry 3 -o "$MODEL.partial" "$MODEL_URL"
  echo "$MODEL_SHA256  $MODEL.partial" | sha256sum -c -
  mv "$MODEL.partial" "$MODEL"
fi
chmod 644 "$MODEL"
echo "Speaker model ready: $MODEL"
"$PY" "$REPO/Scripts/linux-port/speech_bridge_buzz.py" --selftest --data-dir "$DATA_DIR"
