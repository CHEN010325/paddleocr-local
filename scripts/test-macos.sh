#!/usr/bin/env bash
# Check the page, its model list and the model that PANDOCR_ACTIVE_MODEL_ON_START names.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# shellcheck source=scripts/macos-settings.sh
source "$ROOT_DIR/scripts/macos-settings.sh"

MODEL="$(resolve_model_id "${PANDOCR_ACTIVE_MODEL_ON_START:-paddleocr-vl-1.8}")"
PANDOCR_WEB_PYTHON="${PANDOCR_WEB_PYTHON:-$PANDOCR_WEB_MACOS_VENV/bin/python}"
if [[ ! -x "$PANDOCR_WEB_PYTHON" ]]; then
  PANDOCR_WEB_PYTHON="${PYTHON_BIN:-python3}"
fi

"$PANDOCR_WEB_PYTHON" - "$(service_url "$PANDOCR_HOST" "$PANDOCR_PORT" "")" \
  "$(model_health_url "$MODEL")" "$MODEL" "$(model_label "$MODEL")" <<'PY'
import json
import os
import sys
import urllib.request

web, health, model, label = sys.argv[1:]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # These are local addresses.


def read(url, token=None):
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with opener.open(request, timeout=10) as response:
            return response.read()
    except OSError as error:
        sys.exit(f"[FAILED] {url}: {error}")


read(f"{web}/healthz")
print("[OK] WebUI")
models = json.loads(read(f"{web}/api/models", os.environ.get("PANDOCR_API_TOKEN")))
if model not in {item.get("id") for item in models.get("data", [])}:
    sys.exit(f"[FAILED] {label} is missing from /api/models")
print("[OK] The model list has", label)
read(health)
print("[OK]", label, "service")
PY

if [[ "$MODEL" == paddleocr-vl-1.8 && "$PANDOCR_MACOS_BACKEND" == mlx ]]; then
  curl --noproxy '*' -fsS --max-time 10 "$(service_url "$MLX_HOST" "$MLX_PORT" /v1/models)" >/dev/null
  echo "[OK] MLX-VLM service"
fi
echo "macOS services OK"
