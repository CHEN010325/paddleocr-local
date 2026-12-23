#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

truthy() {
  case "${1:-}" in
    1|true|TRUE|yes|YES|y|Y|on|ON) return 0 ;;
    *) return 1 ;;
  esac
}

VENV_DIR="${PANDOCR_MACOS_VENV:-.venv-macos}"
UNLIMITED_OCR_MACOS_VENV="${UNLIMITED_OCR_MACOS_VENV:-.venv-unlimited-ocr-macos}"
OVISOCR2_MACOS_VENV="${OVISOCR2_MACOS_VENV:-.venv-ovisocr3-macos}"
HPD_PARSING_MACOS_VENV="${HPD_PARSING_MACOS_VENV:-.venv-hpd-parsing-macos}"
MODEL_ENABLE_FLAGS_EXPLICIT=0
if [[ -n "${PANDOCR_ENABLE_PADDLEOCR_VL+x}${PANDOCR_ENABLE_PPOCRV6+x}${PANDOCR_ENABLE_UNLIMITED_OCR+x}${PANDOCR_ENABLE_HPD_PARSING+x}${PANDOCR_ENABLE_OVISOCR2+x}" ]]; then
  MODEL_ENABLE_FLAGS_EXPLICIT=1
fi
ACTIVE_MODEL_EXPLICIT=0
if [[ -n "${PANDOCR_ACTIVE_MODEL_ON_START+x}" ]]; then
  ACTIVE_MODEL_EXPLICIT=1
fi

PANDOCR_ACTIVE_MODEL_ON_START="${PANDOCR_ACTIVE_MODEL_ON_START:-paddleocr-vl-1.8}"
if [[ "$PANDOCR_ACTIVE_MODEL_ON_START" == "paddleocr-vl-1.6" ]]; then
  PANDOCR_ACTIVE_MODEL_ON_START=paddleocr-vl-1.8
elif [[ "$PANDOCR_ACTIVE_MODEL_ON_START" == ovisocr3 ]]; then
  PANDOCR_ACTIVE_MODEL_ON_START=ovisocr2
fi
PANDOCR_ENABLE_PADDLEOCR_VL="${PANDOCR_ENABLE_PADDLEOCR_VL:-0}"
PANDOCR_ENABLE_PPOCRV6="${PANDOCR_ENABLE_PPOCRV6:-0}"
PANDOCR_ENABLE_UNLIMITED_OCR="${PANDOCR_ENABLE_UNLIMITED_OCR:-0}"
PANDOCR_ENABLE_HPD_PARSING="${PANDOCR_ENABLE_HPD_PARSING:-0}"
PANDOCR_ENABLE_OVISOCR2="${PANDOCR_ENABLE_OVISOCR2:-0}"
PANDOCR_SKIP_WEB="${PANDOCR_SKIP_WEB:-0}"
PANDOCR_MODEL_CONTROL="${PANDOCR_MODEL_CONTROL:-none}"
PANDOCR_MODEL_CONTROLLER_URL="${PANDOCR_MODEL_CONTROLLER_URL:-}"
PANDOCR_MODEL_CONTROLLER_TOKEN="${PANDOCR_MODEL_CONTROLLER_TOKEN:-}"

if (( MODEL_ENABLE_FLAGS_EXPLICIT == 0 )); then
  case "$PANDOCR_ACTIVE_MODEL_ON_START" in
    paddleocr-vl-1.8) PANDOCR_ENABLE_PADDLEOCR_VL=1 ;;
    pp-ocrv6) PANDOCR_ENABLE_PPOCRV6=1 ;;
    unlimited-ocr) PANDOCR_ENABLE_UNLIMITED_OCR=1 ;;
    hpd-parsing) PANDOCR_ENABLE_HPD_PARSING=1 ;;
    ovisocr2) PANDOCR_ENABLE_OVISOCR2=1 ;;
    *)
      echo "Unsupported macOS model: $PANDOCR_ACTIVE_MODEL_ON_START"
      echo "Supported values: paddleocr-vl-1.8, pp-ocrv6, unlimited-ocr, ovisocr3 (ovisocr2), hpd-parsing"
      exit 1
      ;;
  esac
fi

ENABLED_MODEL_COUNT=0
ENABLED_MODEL_ID=""
if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL"; then
  ENABLED_MODEL_COUNT=$((ENABLED_MODEL_COUNT + 1))
  ENABLED_MODEL_ID="paddleocr-vl-1.8"
fi
if truthy "$PANDOCR_ENABLE_PPOCRV6"; then
  ENABLED_MODEL_COUNT=$((ENABLED_MODEL_COUNT + 1))
  ENABLED_MODEL_ID="pp-ocrv6"
fi
if truthy "$PANDOCR_ENABLE_UNLIMITED_OCR"; then
  ENABLED_MODEL_COUNT=$((ENABLED_MODEL_COUNT + 1))
  ENABLED_MODEL_ID="unlimited-ocr"
fi
if truthy "$PANDOCR_ENABLE_HPD_PARSING"; then
  ENABLED_MODEL_COUNT=$((ENABLED_MODEL_COUNT + 1))
  ENABLED_MODEL_ID="hpd-parsing"
fi
if truthy "$PANDOCR_ENABLE_OVISOCR2"; then
  ENABLED_MODEL_COUNT=$((ENABLED_MODEL_COUNT + 1))
  ENABLED_MODEL_ID="ovisocr2"
fi

if (( ENABLED_MODEL_COUNT != 1 )); then
  echo "Exactly one macOS logical model must be enabled; found $ENABLED_MODEL_COUNT."
  echo "Set exactly one PANDOCR_ENABLE_* model flag to 1."
  exit 1
fi
if (( ACTIVE_MODEL_EXPLICIT == 1 )) && [[ "$PANDOCR_ACTIVE_MODEL_ON_START" != "$ENABLED_MODEL_ID" ]]; then
  echo "PANDOCR_ACTIVE_MODEL_ON_START=$PANDOCR_ACTIVE_MODEL_ON_START does not match enabled model $ENABLED_MODEL_ID."
  exit 1
fi

PANDOCR_ACTIVE_MODEL_ON_START="$ENABLED_MODEL_ID"
PANDOCR_MODEL_CATALOG="${PANDOCR_MODEL_CATALOG:-$ENABLED_MODEL_ID}"
NORMALIZED_MODEL_CATALOG="${PANDOCR_MODEL_CATALOG//[[:space:]]/}"
if [[ -z "$NORMALIZED_MODEL_CATALOG" ]]; then
  PANDOCR_MODEL_CATALOG="$ENABLED_MODEL_ID"
fi

echo "Selected macOS logical model: $ENABLED_MODEL_ID"

if truthy "${PANDOCR_MODEL_SELECTION_CHECK_ONLY:-0}"; then
  echo "macOS model selection is valid; no services were changed."
  exit 0
fi

if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL" || truthy "$PANDOCR_ENABLE_PPOCRV6"; then
  if [[ ! -f "$VENV_DIR/bin/activate" ]]; then
    echo "PaddleOCR virtual environment not found: $VENV_DIR"
    echo "Run: bash scripts/setup-macos.sh"
    exit 1
  fi
  # shellcheck disable=SC1090
  source "$VENV_DIR/bin/activate"
  LAUNCHER_PYTHON="$VENV_DIR/bin/python"
elif truthy "$PANDOCR_ENABLE_HPD_PARSING"; then
  LAUNCHER_PYTHON="$HPD_PARSING_MACOS_VENV/bin/python"
elif truthy "$PANDOCR_ENABLE_UNLIMITED_OCR"; then
  LAUNCHER_PYTHON="$UNLIMITED_OCR_MACOS_VENV/bin/python"
elif truthy "$PANDOCR_ENABLE_OVISOCR2"; then
  LAUNCHER_PYTHON="$OVISOCR2_MACOS_VENV/bin/python"
else
  echo "No macOS OCR model is enabled."
  exit 1
fi

if [[ "$PANDOCR_SKIP_WEB" != 1 ]]; then
  source "$ROOT_DIR/scripts/macos-web.sh"
  prepare_macos_web "$LAUNCHER_PYTHON"
fi
mkdir -p logs run data/tasks
touch logs/paddlex.log logs/pandocr-web.log logs/mlx-vlm.log logs/unlimited-ocr.log logs/ovisocr2.log

STATE_FILE="run/macos-services.env"
EXPECTED_STATE_FILE="run/macos-services.expected.env"
GENERATED_MLX_PIPELINE="run/pipeline_config_macos_mlx.generated.yaml"
MLX_PIPELINE_TEMPLATE="pipeline_config_macos_mlx.template.yaml"

PADDLEX_HOST="${PADDLEX_HOST:-127.0.0.1}"
PADDLEX_PORT="${PADDLEX_PORT:-8081}"
PANDOCR_MACOS_BACKEND="${PANDOCR_MACOS_BACKEND:-native}"
MLX_HOST="${MLX_HOST:-127.0.0.1}"
MLX_PORT="${MLX_PORT:-8111}"
MLX_MODEL="${MLX_MODEL:-PaddlePaddle/PaddleOCR-VL-1.8}"
PADDLE_OCR_HOST="${PADDLE_OCR_HOST:-127.0.0.1}"
PADDLE_OCR_PORT="${PADDLE_OCR_PORT:-8082}"
UNLIMITED_OCR_HOST="${UNLIMITED_OCR_HOST:-127.0.0.1}"
UNLIMITED_OCR_API_PORT="${UNLIMITED_OCR_API_PORT:-8083}"
UNLIMITED_OCR_MODEL_NAME="${UNLIMITED_OCR_MODEL_NAME:-baidu/Unlimited-OCR-2}"
UNLIMITED_OCR_MODEL_REVISION="${UNLIMITED_OCR_MODEL_REVISION:-9cf077c4b206e0e2a31879df937b0b0bcba3661c}"
UNLIMITED_OCR_BACKEND="${UNLIMITED_OCR_BACKEND:-transformers}"
UNLIMITED_OCR_SUPPORTED_BACKENDS="${UNLIMITED_OCR_SUPPORTED_BACKENDS:-transformers}"
UNLIMITED_OCR_PRELOAD="${UNLIMITED_OCR_PRELOAD:-0}"
UNLIMITED_OCR_HF_HOME="${UNLIMITED_OCR_HF_HOME:-$ROOT_DIR/model_cache_unlimited_ocr_macos}"
UNLIMITED_OCR_TRANSFORMERS_DEVICE="${UNLIMITED_OCR_TRANSFORMERS_DEVICE:-auto}"
UNLIMITED_OCR_TRANSFORMERS_DTYPE="${UNLIMITED_OCR_TRANSFORMERS_DTYPE:-auto}"
UNLIMITED_OCR_ATTENTION_IMPLEMENTATION="${UNLIMITED_OCR_ATTENTION_IMPLEMENTATION:-eager}"
UNLIMITED_OCR_DISABLE_XET="${UNLIMITED_OCR_DISABLE_XET:-1}"
UNLIMITED_OCR_HF_HUB_DOWNLOAD_TIMEOUT="${UNLIMITED_OCR_HF_HUB_DOWNLOAD_TIMEOUT:-${HF_HUB_DOWNLOAD_TIMEOUT:-120}}"
UNLIMITED_OCR_HF_HUB_ETAG_TIMEOUT="${UNLIMITED_OCR_HF_HUB_ETAG_TIMEOUT:-${HF_HUB_ETAG_TIMEOUT:-30}}"
UNLIMITED_OCR_PDF_DPI="${UNLIMITED_OCR_PDF_DPI:-180}"
UNLIMITED_OCR_MAX_PAGES_PER_REQUEST="${UNLIMITED_OCR_MAX_PAGES_PER_REQUEST:-50}"
UNLIMITED_OCR_MAX_RENDER_PIXELS="${UNLIMITED_OCR_MAX_RENDER_PIXELS:-60000000}"
UNLIMITED_OCR_MAX_TOKENS="${UNLIMITED_OCR_MAX_TOKENS:-4096}"
UNLIMITED_OCR_STREAM_HEARTBEAT_SECONDS="${UNLIMITED_OCR_STREAM_HEARTBEAT_SECONDS:-20}"
UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY="${UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY:-1}"
UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE="${UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE:-640}"
UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS="${UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS:-4096}"
OVISOCR2_HOST="${OVISOCR2_HOST:-127.0.0.1}"
OVISOCR2_API_PORT="${OVISOCR2_API_PORT:-8084}"
OVISOCR2_MODEL_NAME="${OVISOCR2_MODEL_NAME:-ATH-MaaS/OvisOCR3}"
OVISOCR2_MODEL_REVISION="${OVISOCR2_MODEL_REVISION:-4833d5d2afa6e769ee933f024504d67ace80a24c}"
# Upgrade known second-generation defaults without rewriting existing settings files.
case "$OVISOCR2_MODEL_NAME" in ATH-MaaS/OvisOCR2|AIDC-AI/OvisOCR2)
  OVISOCR2_MODEL_NAME=ATH-MaaS/OvisOCR3
  OVISOCR2_MODEL_REVISION=4833d5d2afa6e769ee933f024504d67ace80a24c ;;
esac
OVISOCR2_BACKEND="${OVISOCR2_BACKEND:-mlx}"
OVISOCR2_HF_HOME="${OVISOCR2_HF_HOME:-$ROOT_DIR/model_cache_ovisocr3_macos}"
OVISOCR2_TRANSFORMERS_DEVICE="${OVISOCR2_TRANSFORMERS_DEVICE:-mps}"
OVISOCR2_TRANSFORMERS_DTYPE="${OVISOCR2_TRANSFORMERS_DTYPE:-float16}"
OVISOCR2_ATTENTION_IMPLEMENTATION="${OVISOCR2_ATTENTION_IMPLEMENTATION:-eager}"
OVISOCR2_PDF_DPI="${OVISOCR2_PDF_DPI:-180}"
OVISOCR2_MAX_TOKENS="${OVISOCR2_MAX_TOKENS:-16384}"
OVISOCR2_MAX_PIXELS="${OVISOCR2_MAX_PIXELS:-1048576}"
OVISOCR2_RESTART_CHECK_INTERVAL="${OVISOCR2_RESTART_CHECK_INTERVAL:-128}"
PANDOCR_HOST="${PANDOCR_HOST:-127.0.0.1}"
PANDOCR_PORT="${PANDOCR_PORT:-8000}"
PADDLE_REQUEST_TIMEOUT="${PADDLE_REQUEST_TIMEOUT:-3600}"
PANDOCR_MAX_UPLOAD_MB="${PANDOCR_MAX_UPLOAD_MB:-512}"
PANDOCR_MAX_CONCURRENT_OCR="${PANDOCR_MAX_CONCURRENT_OCR:-1}"
PANDOCR_ENFORCE_ORIGIN_CHECK="${PANDOCR_ENFORCE_ORIGIN_CHECK:-1}"
PANDOCR_API_TOKEN="${PANDOCR_API_TOKEN:-}"
PANDOCR_ENABLE_API_DOCS="${PANDOCR_ENABLE_API_DOCS:-0}"
PADDLEOCR_VL_MODEL_NAME="${PADDLEOCR_VL_MODEL_NAME:-PaddleOCR-VL-1.8-0.9B}"
PPOCR_V6_MODEL_NAME="${PPOCR_V6_MODEL_NAME:-PP-OCRv6_medium}"
PANDOCR_CORS_ORIGINS="${PANDOCR_CORS_ORIGINS:-http://localhost:${PANDOCR_PORT},http://127.0.0.1:${PANDOCR_PORT}}"
PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="${PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK:-True}"
STARTUP_TIMEOUT_SECONDS="${STARTUP_TIMEOUT_SECONDS:-900}"
PADDLEX_PIPELINE_IS_CUSTOM=0
if [[ -n "${PADDLEX_PIPELINE:-}" ]]; then
  PADDLEX_PIPELINE_IS_CUSTOM=1
fi

case "$PANDOCR_MACOS_BACKEND" in
  native)
    PADDLEX_PIPELINE="${PADDLEX_PIPELINE:-PaddleOCR-VL-1.8}"
    ;;
  mlx)
    PADDLEX_PIPELINE="${PADDLEX_PIPELINE:-$GENERATED_MLX_PIPELINE}"
    ;;
  *)
    echo "Unsupported PANDOCR_MACOS_BACKEND: $PANDOCR_MACOS_BACKEND"
    echo "Supported values: native, mlx"
    exit 1
    ;;
esac

generate_mlx_pipeline_config() {
  "$LAUNCHER_PYTHON" - "$MLX_PIPELINE_TEMPLATE" "$GENERATED_MLX_PIPELINE" "$MLX_HOST" "$MLX_PORT" "$MLX_MODEL" <<'PY'
from pathlib import Path
import sys

template_path, output_path, host, port, model = sys.argv[1:]
template = Path(template_path).read_text(encoding="utf-8")
text = template.replace("__MLX_SERVER_URL__", f"http://{host}:{port}/")
text = text.replace("__MLX_MODEL__", model)
Path(output_path).write_text(text, encoding="utf-8")
PY
}

WEB_SETTINGS=""
if [[ "$PANDOCR_SKIP_WEB" != 1 ]]; then
  # Detect changes to credentials and controller routing without putting tokens
  # in the process arguments or in either service state file.
  WEB_SETTINGS="$(printf '%s\0' "$PANDOCR_API_TOKEN" "$PANDOCR_MODEL_CONTROL" \
    "$PANDOCR_MODEL_CONTROLLER_URL" "$PANDOCR_MODEL_CONTROLLER_TOKEN" "$PANDOCR_CORS_ORIGINS" \
    "$PANDOCR_ENABLE_API_DOCS" "$PANDOCR_MAX_UPLOAD_MB" "$PADDLE_REQUEST_TIMEOUT" |
    "$PANDOCR_WEB_PYTHON" -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())')"
fi

write_expected_state() {
  cat > "$EXPECTED_STATE_FILE" <<EOF
WEB_SETTINGS=$WEB_SETTINGS
PANDOCR_MACOS_BACKEND=$PANDOCR_MACOS_BACKEND
PANDOCR_MACOS_VENV=$VENV_DIR
PADDLEX_PIPELINE=$PADDLEX_PIPELINE
PADDLEX_HOST=$PADDLEX_HOST
PADDLEX_PORT=$PADDLEX_PORT
PANDOCR_HOST=$PANDOCR_HOST
PANDOCR_PORT=$PANDOCR_PORT
PADDLEOCR_VL_MODEL_NAME=$PADDLEOCR_VL_MODEL_NAME
PPOCR_V6_MODEL_NAME=$PPOCR_V6_MODEL_NAME
PANDOCR_MAX_CONCURRENT_OCR=$PANDOCR_MAX_CONCURRENT_OCR
PANDOCR_ENFORCE_ORIGIN_CHECK=$PANDOCR_ENFORCE_ORIGIN_CHECK
PANDOCR_MODEL_CATALOG=$PANDOCR_MODEL_CATALOG
PANDOCR_ACTIVE_MODEL_ON_START=$PANDOCR_ACTIVE_MODEL_ON_START
PANDOCR_WEB_PYTHON=${PANDOCR_WEB_PYTHON:-}
PANDOCR_ENABLE_PADDLEOCR_VL=$PANDOCR_ENABLE_PADDLEOCR_VL
PANDOCR_ENABLE_PPOCRV6=$PANDOCR_ENABLE_PPOCRV6
PADDLE_OCR_HOST=$PADDLE_OCR_HOST
PADDLE_OCR_PORT=$PADDLE_OCR_PORT
PANDOCR_ENABLE_UNLIMITED_OCR=$PANDOCR_ENABLE_UNLIMITED_OCR
UNLIMITED_OCR_HOST=$UNLIMITED_OCR_HOST
UNLIMITED_OCR_API_PORT=$UNLIMITED_OCR_API_PORT
UNLIMITED_OCR_MACOS_VENV=$UNLIMITED_OCR_MACOS_VENV
UNLIMITED_OCR_MODEL_NAME=$UNLIMITED_OCR_MODEL_NAME
UNLIMITED_OCR_MODEL_REVISION=$UNLIMITED_OCR_MODEL_REVISION
UNLIMITED_OCR_BACKEND=$UNLIMITED_OCR_BACKEND
UNLIMITED_OCR_SUPPORTED_BACKENDS=$UNLIMITED_OCR_SUPPORTED_BACKENDS
UNLIMITED_OCR_PRELOAD=$UNLIMITED_OCR_PRELOAD
UNLIMITED_OCR_HF_HOME=$UNLIMITED_OCR_HF_HOME
UNLIMITED_OCR_TRANSFORMERS_DEVICE=$UNLIMITED_OCR_TRANSFORMERS_DEVICE
UNLIMITED_OCR_TRANSFORMERS_DTYPE=$UNLIMITED_OCR_TRANSFORMERS_DTYPE
UNLIMITED_OCR_ATTENTION_IMPLEMENTATION=$UNLIMITED_OCR_ATTENTION_IMPLEMENTATION
UNLIMITED_OCR_DISABLE_XET=$UNLIMITED_OCR_DISABLE_XET
UNLIMITED_OCR_HF_HUB_DOWNLOAD_TIMEOUT=$UNLIMITED_OCR_HF_HUB_DOWNLOAD_TIMEOUT
UNLIMITED_OCR_HF_HUB_ETAG_TIMEOUT=$UNLIMITED_OCR_HF_HUB_ETAG_TIMEOUT
UNLIMITED_OCR_PDF_DPI=$UNLIMITED_OCR_PDF_DPI
UNLIMITED_OCR_MAX_PAGES_PER_REQUEST=$UNLIMITED_OCR_MAX_PAGES_PER_REQUEST
UNLIMITED_OCR_MAX_RENDER_PIXELS=$UNLIMITED_OCR_MAX_RENDER_PIXELS
UNLIMITED_OCR_MAX_TOKENS=$UNLIMITED_OCR_MAX_TOKENS
UNLIMITED_OCR_STREAM_HEARTBEAT_SECONDS=$UNLIMITED_OCR_STREAM_HEARTBEAT_SECONDS
UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY=$UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY
UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE=$UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE
UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS=$UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS
PANDOCR_ENABLE_HPD_PARSING=$PANDOCR_ENABLE_HPD_PARSING
HPD_PARSING_MACOS_VENV=$HPD_PARSING_MACOS_VENV
HPD_PARSING_HOST=${HPD_PARSING_HOST:-127.0.0.1}
HPD_PARSING_API_PORT=${HPD_PARSING_API_PORT:-8085}
HPD_PARSING_BACKEND_PORT=${HPD_PARSING_BACKEND_PORT:-8118}
HPD_PARSING_MAX_TOKENS=${HPD_PARSING_MAX_TOKENS:-4096}
HPD_PARSING_MODEL_REVISION=${HPD_PARSING_MODEL_REVISION:-}
HPD_PARSING_MODEL_NAME=${HPD_PARSING_MODEL_NAME:-PaddlePaddle/HPD-Parsing}
PANDOCR_ENABLE_OVISOCR2=$PANDOCR_ENABLE_OVISOCR2
OVISOCR2_HOST=$OVISOCR2_HOST
OVISOCR2_API_PORT=$OVISOCR2_API_PORT
OVISOCR2_MACOS_VENV=$OVISOCR2_MACOS_VENV
OVISOCR2_MODEL_NAME=$OVISOCR2_MODEL_NAME
OVISOCR2_MODEL_REVISION=$OVISOCR2_MODEL_REVISION
OVISOCR2_BACKEND=$OVISOCR2_BACKEND
OVISOCR2_HF_HOME=$OVISOCR2_HF_HOME
OVISOCR2_TRANSFORMERS_DEVICE=$OVISOCR2_TRANSFORMERS_DEVICE
OVISOCR2_TRANSFORMERS_DTYPE=$OVISOCR2_TRANSFORMERS_DTYPE
OVISOCR2_ATTENTION_IMPLEMENTATION=$OVISOCR2_ATTENTION_IMPLEMENTATION
OVISOCR2_PDF_DPI=$OVISOCR2_PDF_DPI
OVISOCR2_MAX_TOKENS=$OVISOCR2_MAX_TOKENS
OVISOCR2_MAX_PIXELS=$OVISOCR2_MAX_PIXELS
OVISOCR2_RESTART_CHECK_INTERVAL=$OVISOCR2_RESTART_CHECK_INTERVAL
MLX_HOST=$MLX_HOST
MLX_PORT=$MLX_PORT
MLX_MODEL=$MLX_MODEL
EOF
}

pid_from_file() {
  local pid_file="$1"
  [[ -f "$pid_file" ]] || return 1
  local pid
  pid="$(cat "$pid_file" 2>/dev/null || true)"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  echo "$pid"
}

is_running() {
  local pid_file="$1"
  local pid
  pid="$(pid_from_file "$pid_file")" || return 1
  kill -0 "$pid" >/dev/null 2>&1
}

is_expected_process() {
  local pid_file="$1"
  local expected="$2"
  local pid
  pid="$(pid_from_file "$pid_file")" || return 1
  kill -0 "$pid" >/dev/null 2>&1 || return 1
  ps -ww -p "$pid" -o command= 2>/dev/null | grep -Fq "$expected"
}

has_running_service() {
  local name
  for name in pandocr-web paddlex ppocrv6 mlx-vlm unlimited-ocr hpd-parsing hpd-parsing-backend ovisocr2; do
    if is_running "run/$name.pid"; then return 0; fi
  done
  return 1
}

has_running_non_target_model() {
  if [[ "$ENABLED_MODEL_ID" != paddleocr-vl-1.8 ]]; then
    is_expected_process run/paddlex.pid "paddlex --serve" && return 0
  fi
  if [[ "$ENABLED_MODEL_ID" != paddleocr-vl-1.8 || "$PANDOCR_MACOS_BACKEND" != mlx ]]; then
    is_expected_process run/mlx-vlm.pid "mlx_vlm.server" && return 0
  fi
  if [[ "$ENABLED_MODEL_ID" != pp-ocrv6 ]]; then
    is_expected_process run/ppocrv6.pid "paddlex --serve" && return 0
  fi
  if [[ "$ENABLED_MODEL_ID" != unlimited-ocr ]]; then
    is_expected_process run/unlimited-ocr.pid "unlimited_ocr_adapter:app" && return 0
  fi
  if [[ "$ENABLED_MODEL_ID" != ovisocr2 ]]; then
    is_expected_process run/ovisocr2.pid "ovisocr2_adapter:app" && return 0
  fi
  if [[ "$ENABLED_MODEL_ID" != hpd-parsing ]]; then
    is_expected_process run/hpd-parsing.pid "hpd_parsing_adapter:app" && return 0
    is_expected_process run/hpd-parsing-backend.pid "hpd_parsing_macos_server:app" && return 0
  fi
  return 1
}


wait_for_http() {
  local url="$1"
  local name="$2"
  local pid_file="${3:-}"
  local deadline=$((SECONDS + STARTUP_TIMEOUT_SECONDS))
  while true; do
    if [[ -n "$pid_file" ]] && ! is_running "$pid_file"; then
      echo "$name exited before becoming ready. See the startup log below."
      return 1
    fi
    if curl --connect-timeout 2 --max-time 5 -fsS "$url" >/dev/null 2>&1; then
      return 0
    fi
    if (( SECONDS >= deadline )); then
      echo "$name did not become ready within ${STARTUP_TIMEOUT_SECONDS}s."
      return 1
    fi
    sleep 3
  done
}
start_detached() {
  local log_file="$1"
  shift
  "$LAUNCHER_PYTHON" - "$ROOT_DIR" "$log_file" "$@" <<'PY'
import os
import subprocess
import sys

root_dir = sys.argv[1]
log_file = sys.argv[2]
command = sys.argv[3:]

os.makedirs(os.path.dirname(log_file), exist_ok=True)
with open(log_file, "ab", buffering=0) as stream:
    process = subprocess.Popen(
        command,
        cwd=root_dir,
        stdin=subprocess.DEVNULL,
        stdout=stream,
        stderr=subprocess.STDOUT,
        env=os.environ.copy(),
        start_new_session=True,
        close_fds=True,
    )

print(process.pid)
PY
}

if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL" && [[ "$PANDOCR_MACOS_BACKEND" == "mlx" && "$PADDLEX_PIPELINE_IS_CUSTOM" == "0" ]]; then
  generate_mlx_pipeline_config
fi

write_expected_state

if [[ "$PANDOCR_SKIP_WEB" != "1" ]] && has_running_service && ! cmp -s "$STATE_FILE" "$EXPECTED_STATE_FILE"; then
  echo "Existing macOS services use a different configuration; restarting them."
  PANDOCR_KEEP_CONTROLLER=1 bash scripts/stop-macos.sh
  if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL" && [[ "$PANDOCR_MACOS_BACKEND" == "mlx" && "$PADDLEX_PIPELINE_IS_CUSTOM" == "0" ]]; then
    generate_mlx_pipeline_config
  fi
  write_expected_state
fi

if has_running_non_target_model; then
  echo "A non-selected macOS model is still running; stopping and verifying all old model processes before starting $ENABLED_MODEL_ID."
  if [[ "$PANDOCR_SKIP_WEB" == "1" ]]; then
    bash scripts/stop-macos-models.sh
  else
    PANDOCR_KEEP_CONTROLLER=1 bash scripts/stop-macos.sh
  fi
  if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL" && [[ "$PANDOCR_MACOS_BACKEND" == "mlx" && "$PADDLEX_PIPELINE_IS_CUSTOM" == "0" ]]; then
    generate_mlx_pipeline_config
  fi
  write_expected_state
fi

if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL" && [[ "$PANDOCR_MACOS_BACKEND" == "mlx" ]]; then
  python scripts/check-mlx-runtime.py || {
    echo "Repair the MLX environment with: INSTALL_MLX_VLM=1 bash scripts/setup-macos.sh"
    exit 1
  }
  if ! command -v mlx_vlm.server >/dev/null 2>&1; then
    echo "mlx_vlm.server was not found."
    echo "Install it with: INSTALL_MLX_VLM=1 bash scripts/setup-macos.sh"
    exit 1
  fi

  if is_expected_process run/mlx-vlm.pid "mlx_vlm.server"; then
    echo "MLX-VLM service already running: $(cat run/mlx-vlm.pid)"
  else
    rm -f run/mlx-vlm.pid
    echo "Starting MLX-VLM service on ${MLX_HOST}:${MLX_PORT} with ${MLX_MODEL}"
    : > logs/mlx-vlm.log
    start_detached logs/mlx-vlm.log \
      mlx_vlm.server \
      --host "$MLX_HOST" \
      --port "$MLX_PORT" \
      --model "$MLX_MODEL" \
      > run/mlx-vlm.pid
  fi

  wait_for_http "http://${MLX_HOST}:${MLX_PORT}/v1/models" "MLX-VLM service" run/mlx-vlm.pid || {
    tail -n 80 logs/mlx-vlm.log || true
    exit 1
  }
fi

if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL"; then
if is_expected_process run/paddlex.pid "paddlex --serve"; then
  echo "PaddleX service already running: $(cat run/paddlex.pid)"
else
  rm -f run/paddlex.pid
  echo "Starting PaddleX PaddleOCR-VL service on ${PADDLEX_HOST}:${PADDLEX_PORT} with ${PADDLEX_PIPELINE}"
  : > logs/paddlex.log
  PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="$PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK" \
    start_detached logs/paddlex.log \
      paddlex --serve \
      --pipeline "$PADDLEX_PIPELINE" \
      --device cpu \
      --host "$PADDLEX_HOST" \
      --port "$PADDLEX_PORT" \
      > run/paddlex.pid
fi

wait_for_http "http://${PADDLEX_HOST}:${PADDLEX_PORT}/health" "PaddleX service" run/paddlex.pid || {
  tail -n 80 logs/paddlex.log || true
  exit 1
}
fi

if truthy "$PANDOCR_ENABLE_PPOCRV6"; then
if is_expected_process run/ppocrv6.pid "paddlex --serve"; then
  echo "PP-OCRv6 service already running: $(cat run/ppocrv6.pid)"
else
  rm -f run/ppocrv6.pid
  echo "Starting PP-OCRv6 service on ${PADDLE_OCR_HOST}:${PADDLE_OCR_PORT} with pipeline_config_ocr_v6.yaml"
  : > logs/ppocrv6.log
  PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="$PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK" \
    start_detached logs/ppocrv6.log \
      paddlex --serve \
      --pipeline pipeline_config_ocr_v6.yaml \
      --device cpu \
      --host "$PADDLE_OCR_HOST" \
      --port "$PADDLE_OCR_PORT" \
      > run/ppocrv6.pid
fi

wait_for_http "http://${PADDLE_OCR_HOST}:${PADDLE_OCR_PORT}/health" "PP-OCRv6 service" run/ppocrv6.pid || {
  tail -n 80 logs/ppocrv6.log || true
  exit 1
}
fi

if truthy "$PANDOCR_ENABLE_UNLIMITED_OCR"; then
  if [[ ! -x "$UNLIMITED_OCR_MACOS_VENV/bin/python" ]]; then
    echo "Unlimited-OCR-2 virtual environment not found: $UNLIMITED_OCR_MACOS_VENV"
    echo "Run: bash scripts/setup-macos-unlimited-ocr.sh"
    exit 1
  fi

  mkdir -p "$UNLIMITED_OCR_HF_HOME"
  if is_expected_process run/unlimited-ocr.pid "unlimited_ocr_adapter:app"; then
    echo "Unlimited-OCR-2 adapter already running: $(cat run/unlimited-ocr.pid)"
  else
    rm -f run/unlimited-ocr.pid
    echo "Starting Unlimited-OCR-2 adapter on ${UNLIMITED_OCR_HOST}:${UNLIMITED_OCR_API_PORT} with ${UNLIMITED_OCR_MODEL_NAME}"
    : > logs/unlimited-ocr.log
    HF_HOME="$UNLIMITED_OCR_HF_HOME" \
    HF_HUB_DISABLE_XET="$UNLIMITED_OCR_DISABLE_XET" \
    HF_HUB_DOWNLOAD_TIMEOUT="$UNLIMITED_OCR_HF_HUB_DOWNLOAD_TIMEOUT" \
    HF_HUB_ETAG_TIMEOUT="$UNLIMITED_OCR_HF_HUB_ETAG_TIMEOUT" \
    PYTORCH_ENABLE_MPS_FALLBACK="${PYTORCH_ENABLE_MPS_FALLBACK:-1}" \
    UNLIMITED_OCR_MODEL_NAME="$UNLIMITED_OCR_MODEL_NAME" \
    UNLIMITED_OCR_MODEL_REVISION="$UNLIMITED_OCR_MODEL_REVISION" \
    UNLIMITED_OCR_BACKEND="$UNLIMITED_OCR_BACKEND" \
    UNLIMITED_OCR_SUPPORTED_BACKENDS="$UNLIMITED_OCR_SUPPORTED_BACKENDS" \
    UNLIMITED_OCR_PRELOAD="$UNLIMITED_OCR_PRELOAD" \
    UNLIMITED_OCR_TRANSFORMERS_DEVICE="$UNLIMITED_OCR_TRANSFORMERS_DEVICE" \
    UNLIMITED_OCR_TRANSFORMERS_DTYPE="$UNLIMITED_OCR_TRANSFORMERS_DTYPE" \
    UNLIMITED_OCR_ATTENTION_IMPLEMENTATION="$UNLIMITED_OCR_ATTENTION_IMPLEMENTATION" \
    UNLIMITED_OCR_PDF_DPI="$UNLIMITED_OCR_PDF_DPI" \
    UNLIMITED_OCR_MAX_PAGES_PER_REQUEST="$UNLIMITED_OCR_MAX_PAGES_PER_REQUEST" \
    UNLIMITED_OCR_MAX_RENDER_PIXELS="$UNLIMITED_OCR_MAX_RENDER_PIXELS" \
    UNLIMITED_OCR_MAX_TOKENS="$UNLIMITED_OCR_MAX_TOKENS" \
    UNLIMITED_OCR_STREAM_HEARTBEAT_SECONDS="$UNLIMITED_OCR_STREAM_HEARTBEAT_SECONDS" \
    UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY="$UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY" \
    UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE="$UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE" \
    UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS="$UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS" \
    PANDOCR_RUNTIME_SETTINGS_FILE="$ROOT_DIR/data/runtime-settings.json" \
      start_detached logs/unlimited-ocr.log \
        "$UNLIMITED_OCR_MACOS_VENV/bin/python" -m uvicorn unlimited_ocr_adapter:app \
        --host "$UNLIMITED_OCR_HOST" \
        --port "$UNLIMITED_OCR_API_PORT" \
        > run/unlimited-ocr.pid
  fi

  wait_for_http "http://${UNLIMITED_OCR_HOST}:${UNLIMITED_OCR_API_PORT}/health" "Unlimited-OCR-2 adapter" run/unlimited-ocr.pid || {
    tail -n 100 logs/unlimited-ocr.log || true
    exit 1
  }
fi

if truthy "$PANDOCR_ENABLE_HPD_PARSING"; then
  HPD_PARSING_HOST="${HPD_PARSING_HOST:-127.0.0.1}"
  HPD_PARSING_API_PORT="${HPD_PARSING_API_PORT:-8085}"
  HPD_PARSING_MODEL_NAME="${HPD_PARSING_MODEL_NAME:-PaddlePaddle/HPD-Parsing}"
  HPD_PARSING_HF_HOME="${HPD_PARSING_HF_HOME:-$ROOT_DIR/model_cache_hpd_parsing_macos}"
  if [[ ! -x "$HPD_PARSING_MACOS_VENV/bin/python" ]]; then
    echo "HPD-Parsing virtual environment not found: $HPD_PARSING_MACOS_VENV"
    echo "Run: bash scripts/setup-macos-hpd-parsing.sh"
    exit 1
  fi

  mkdir -p "$HPD_PARSING_HF_HOME"
  touch logs/hpd-parsing.log
  if ! is_expected_process run/hpd-parsing-backend.pid "hpd_parsing_macos_server:app"; then
    echo "Starting HPD-Parsing MPS backend on ${HPD_PARSING_HOST}:${HPD_PARSING_BACKEND_PORT:-8118}"
    HF_HOME="$HPD_PARSING_HF_HOME" \
    HPD_PARSING_HF_HOME="$HPD_PARSING_HF_HOME" \
    HPD_PARSING_MODEL_NAME="$HPD_PARSING_MODEL_NAME" \
    HPD_PARSING_SERVED_MODEL_NAME="${HPD_PARSING_SERVED_MODEL_NAME:-HPD-Parsing}" \
    HPD_PARSING_MAX_TOKENS="${HPD_PARSING_MAX_TOKENS:-4096}" \
    HPD_PARSING_BACKEND="transformers-mps" \
    HPD_PARSING_DEVICE="${HPD_PARSING_DEVICE:-mps}" \
      start_detached logs/hpd-parsing.log \
        "$HPD_PARSING_MACOS_VENV/bin/python" -m uvicorn hpd_parsing_macos_server:app \
        --host "$HPD_PARSING_HOST" \
        --port "${HPD_PARSING_BACKEND_PORT:-8118}" \
        > run/hpd-parsing-backend.pid
  fi
  wait_for_http "http://${HPD_PARSING_HOST}:${HPD_PARSING_BACKEND_PORT:-8118}/health" "HPD-Parsing MPS backend" run/hpd-parsing-backend.pid || {
    tail -n 100 logs/hpd-parsing.log || true
    exit 1
  }
  if ! is_expected_process run/hpd-parsing.pid "hpd_parsing_adapter:app"; then
    echo "Starting HPD-Parsing adapter on ${HPD_PARSING_HOST}:${HPD_PARSING_API_PORT}"
    HPD_PARSING_SERVER_URL="http://${HPD_PARSING_HOST}:${HPD_PARSING_BACKEND_PORT:-8118}" \
    HPD_PARSING_BACKEND="transformers-mps" \
    HPD_PARSING_SERVED_MODEL_NAME="${HPD_PARSING_SERVED_MODEL_NAME:-HPD-Parsing}" \
    HPD_PARSING_MAX_TOKENS="${HPD_PARSING_MAX_TOKENS:-4096}" \
      start_detached logs/hpd-parsing.log \
        "$HPD_PARSING_MACOS_VENV/bin/python" -m uvicorn hpd_parsing_adapter:app \
        --host "$HPD_PARSING_HOST" \
        --port "$HPD_PARSING_API_PORT" \
        > run/hpd-parsing.pid
  fi

  wait_for_http "http://${HPD_PARSING_HOST}:${HPD_PARSING_API_PORT}/health" "HPD-Parsing MPS service" run/hpd-parsing.pid || {
    tail -n 100 logs/hpd-parsing.log || true
    exit 1
  }
fi

if truthy "$PANDOCR_ENABLE_OVISOCR2"; then
  if [[ ! -x "$OVISOCR2_MACOS_VENV/bin/python" ]]; then
    echo "OvisOCR3 virtual environment not found: $OVISOCR2_MACOS_VENV"
    echo "Run: bash scripts/setup-macos-ovisocr2.sh"
    exit 1
  fi

  mkdir -p "$OVISOCR2_HF_HOME"
  if is_expected_process run/ovisocr2.pid "ovisocr2_adapter:app"; then
    echo "OvisOCR3 adapter already running: $(cat run/ovisocr2.pid)"
  else
    rm -f run/ovisocr2.pid
    echo "Starting OvisOCR3 adapter on ${OVISOCR2_HOST}:${OVISOCR2_API_PORT} with ${OVISOCR2_BACKEND}"
    : > logs/ovisocr2.log
    HF_HOME="$OVISOCR2_HF_HOME" \
    PYTORCH_ENABLE_MPS_FALLBACK="${PYTORCH_ENABLE_MPS_FALLBACK:-1}" \
    OVISOCR2_BACKEND="$OVISOCR2_BACKEND" \
    OVISOCR2_MODEL_NAME="$OVISOCR2_MODEL_NAME" \
    OVISOCR2_MODEL_REVISION="$OVISOCR2_MODEL_REVISION" \
    OVISOCR2_TRANSFORMERS_DEVICE="$OVISOCR2_TRANSFORMERS_DEVICE" \
    OVISOCR2_TRANSFORMERS_DTYPE="$OVISOCR2_TRANSFORMERS_DTYPE" \
    OVISOCR2_ATTENTION_IMPLEMENTATION="$OVISOCR2_ATTENTION_IMPLEMENTATION" \
    OVISOCR2_PDF_DPI="$OVISOCR2_PDF_DPI" \
    OVISOCR2_MAX_TOKENS="$OVISOCR2_MAX_TOKENS" \
    OVISOCR2_MAX_PIXELS="$OVISOCR2_MAX_PIXELS" \
    OVISOCR2_RESTART_CHECK_INTERVAL="$OVISOCR2_RESTART_CHECK_INTERVAL" \
      start_detached logs/ovisocr2.log \
        "$OVISOCR2_MACOS_VENV/bin/python" -m uvicorn ovisocr2_adapter:app \
        --host "$OVISOCR2_HOST" \
        --port "$OVISOCR2_API_PORT" \
        > run/ovisocr2.pid
  fi

  wait_for_http "http://${OVISOCR2_HOST}:${OVISOCR2_API_PORT}/health" "OvisOCR3 adapter" run/ovisocr2.pid || {
    tail -n 100 logs/ovisocr2.log || true
    exit 1
  }
fi

if [[ "$PANDOCR_SKIP_WEB" == "1" ]]; then
  echo "Keeping existing PaddleOCR Local WebUI while switching models."
elif is_expected_process run/pandocr-web.pid "server.py"; then
  echo "PaddleOCR Local Web service already running: $(cat run/pandocr-web.pid)"
else
  rm -f run/pandocr-web.pid
  echo "Starting PaddleOCR Local WebUI on ${PANDOCR_HOST}:${PANDOCR_PORT}"
  : > logs/pandocr-web.log
  PADDLE_SERVICE_URL="http://${PADDLEX_HOST}:${PADDLEX_PORT}/layout-parsing" \
  PADDLE_OCR_SERVICE_URL="http://${PADDLE_OCR_HOST}:${PADDLE_OCR_PORT}/ocr" \
  UNLIMITED_OCR_SERVICE_URL="http://${UNLIMITED_OCR_HOST}:${UNLIMITED_OCR_API_PORT}/ocr" \
  HPD_PARSING_SERVICE_URL="http://${HPD_PARSING_HOST:-127.0.0.1}:${HPD_PARSING_API_PORT:-8085}/ocr" \
  OVISOCR2_SERVICE_URL="http://${OVISOCR2_HOST}:${OVISOCR2_API_PORT}/ocr" \
  PADDLEOCR_VL_MODEL_NAME="$PADDLEOCR_VL_MODEL_NAME" \
  PPOCR_V6_MODEL_NAME="$PPOCR_V6_MODEL_NAME" \
  UNLIMITED_OCR_MODEL_NAME="$UNLIMITED_OCR_MODEL_NAME" \
  UNLIMITED_OCR_MODEL_REVISION="$UNLIMITED_OCR_MODEL_REVISION" \
  UNLIMITED_OCR_BACKEND="$UNLIMITED_OCR_BACKEND" \
  UNLIMITED_OCR_PRELOAD="$UNLIMITED_OCR_PRELOAD" \
  UNLIMITED_OCR_API_PORT="$UNLIMITED_OCR_API_PORT" \
  UNLIMITED_OCR_SUPPORTED_BACKENDS="$UNLIMITED_OCR_SUPPORTED_BACKENDS" \
  UNLIMITED_OCR_PDF_DPI="$UNLIMITED_OCR_PDF_DPI" \
  UNLIMITED_OCR_MAX_PAGES_PER_REQUEST="$UNLIMITED_OCR_MAX_PAGES_PER_REQUEST" \
  UNLIMITED_OCR_MAX_RENDER_PIXELS="$UNLIMITED_OCR_MAX_RENDER_PIXELS" \
  UNLIMITED_OCR_MAX_TOKENS="$UNLIMITED_OCR_MAX_TOKENS" \
  OVISOCR2_MODEL_NAME="$OVISOCR2_MODEL_NAME" \
  OVISOCR2_API_PORT="$OVISOCR2_API_PORT" \
  PADDLE_REQUEST_TIMEOUT="$PADDLE_REQUEST_TIMEOUT" \
  PANDOCR_TASK_DATA_DIR="$ROOT_DIR/data/tasks" \
  PANDOCR_CORS_ORIGINS="$PANDOCR_CORS_ORIGINS" \
  PANDOCR_MAX_UPLOAD_MB="$PANDOCR_MAX_UPLOAD_MB" \
  PANDOCR_MAX_CONCURRENT_OCR="$PANDOCR_MAX_CONCURRENT_OCR" \
  PANDOCR_ENFORCE_ORIGIN_CHECK="$PANDOCR_ENFORCE_ORIGIN_CHECK" \
  PANDOCR_API_TOKEN="$PANDOCR_API_TOKEN" \
  PANDOCR_ENABLE_API_DOCS="$PANDOCR_ENABLE_API_DOCS" \
  PANDOCR_ENABLE_UNLIMITED_OCR="$PANDOCR_ENABLE_UNLIMITED_OCR" \
  PANDOCR_ENABLE_HPD_PARSING="$PANDOCR_ENABLE_HPD_PARSING" \
  HPD_PARSING_MODEL_NAME="${HPD_PARSING_MODEL_NAME:-PaddlePaddle/HPD-Parsing}" \
  PANDOCR_ENABLE_OVISOCR2="$PANDOCR_ENABLE_OVISOCR2" \
  PANDOCR_MODEL_CATALOG="$PANDOCR_MODEL_CATALOG" \
  PANDOCR_ACTIVE_MODEL_ON_START="$PANDOCR_ACTIVE_MODEL_ON_START" \
  PANDOCR_MODEL_CONTROL="$PANDOCR_MODEL_CONTROL" \
  PANDOCR_MODEL_CONTROLLER_URL="$PANDOCR_MODEL_CONTROLLER_URL" \
  PANDOCR_MODEL_CONTROLLER_TOKEN="$PANDOCR_MODEL_CONTROLLER_TOKEN" \
  PANDOCR_HOST="$PANDOCR_HOST" \
  PANDOCR_PORT="$PANDOCR_PORT" \
    start_detached logs/pandocr-web.log "$PANDOCR_WEB_PYTHON" server.py > run/pandocr-web.pid
fi

if [[ "$PANDOCR_SKIP_WEB" != "1" ]]; then
  wait_for_http "http://${PANDOCR_HOST}:${PANDOCR_PORT}/" "PaddleOCR Local Web service" run/pandocr-web.pid || {
    tail -n 80 logs/pandocr-web.log || true
    exit 1
  }
fi

echo "PaddleOCR Local model is ready."
if [[ "$PANDOCR_SKIP_WEB" != "1" ]]; then
  echo "WebUI: http://${PANDOCR_HOST}:${PANDOCR_PORT}"
fi
if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL"; then
  echo "PaddleOCR-VL API: http://${PADDLEX_HOST}:${PADDLEX_PORT}"
fi
if truthy "$PANDOCR_ENABLE_PPOCRV6"; then
  echo "PP-OCRv6 API: http://${PADDLE_OCR_HOST}:${PADDLE_OCR_PORT}"
fi
if truthy "$PANDOCR_ENABLE_UNLIMITED_OCR"; then
  echo "Unlimited-OCR-2 API: http://${UNLIMITED_OCR_HOST}:${UNLIMITED_OCR_API_PORT}"
fi
if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL" && [[ "$PANDOCR_MACOS_BACKEND" == "mlx" ]]; then
  echo "MLX-VLM: http://${MLX_HOST}:${MLX_PORT}"
fi
if truthy "$PANDOCR_ENABLE_HPD_PARSING"; then
  echo "HPD-Parsing API: http://${HPD_PARSING_HOST:-127.0.0.1}:${HPD_PARSING_API_PORT:-8085}"
fi
if truthy "$PANDOCR_ENABLE_OVISOCR2"; then
  echo "OvisOCR3 API: http://${OVISOCR2_HOST}:${OVISOCR2_API_PORT}"
fi
cp "$EXPECTED_STATE_FILE" "$STATE_FILE"
