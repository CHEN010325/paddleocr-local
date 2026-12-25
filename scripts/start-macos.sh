#!/usr/bin/env bash
# Start one model and the page. The settings are environment variables; their
# defaults are in scripts/macos-settings.sh.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# shellcheck source=scripts/macos-settings.sh
source "$ROOT_DIR/scripts/macos-settings.sh"
# shellcheck source=scripts/macos-process.sh
source "$ROOT_DIR/scripts/macos-process.sh"
# shellcheck source=scripts/macos-python.sh
source "$ROOT_DIR/scripts/macos-python.sh"

# The model comes from PANDOCR_ACTIVE_MODEL_ON_START, or from the one
# PANDOCR_ENABLE_* flag that is set. Models share one memory, so never two.
ENABLED_MODELS=""
ENABLED_MODEL_COUNT=0
FLAGS_ARE_SET=0
for entry in PADDLEOCR_VL:paddleocr-vl-1.8 PPOCRV6:pp-ocrv6 UNLIMITED_OCR:unlimited-ocr \
             HPD_PARSING:hpd-parsing OVISOCR2:ovisocr2; do
  flag="PANDOCR_ENABLE_${entry%%:*}"
  if [[ -n "${!flag+x}" ]]; then FLAGS_ARE_SET=1; fi
  if truthy "${!flag:-0}"; then
    ENABLED_MODELS="${entry#*:}"
    ENABLED_MODEL_COUNT=$((ENABLED_MODEL_COUNT + 1))
  fi
done
if ((FLAGS_ARE_SET)); then
  if ((ENABLED_MODEL_COUNT != 1)); then
    echo "Exactly one macOS logical model must be enabled; found $ENABLED_MODEL_COUNT."
    echo "Set PANDOCR_ACTIVE_MODEL_ON_START to the model, or exactly one PANDOCR_ENABLE_* flag to 1."
    exit 1
  fi
  MODEL="$ENABLED_MODELS"
  if [[ -n "${PANDOCR_ACTIVE_MODEL_ON_START:-}" ]] &&
     [[ "$(resolve_model_id "$PANDOCR_ACTIVE_MODEL_ON_START")" != "$MODEL" ]]; then
    echo "PANDOCR_ACTIVE_MODEL_ON_START=$PANDOCR_ACTIVE_MODEL_ON_START does not match enabled model $MODEL."
    exit 1
  fi
else
  MODEL="$(resolve_model_id "${PANDOCR_ACTIVE_MODEL_ON_START:-paddleocr-vl-1.8}")"
fi
export PANDOCR_ACTIVE_MODEL_ON_START="$MODEL"
if [[ -z "${PANDOCR_MODEL_CATALOG:-}" || -z "${PANDOCR_MODEL_CATALOG//[[:space:]]/}" ]]; then
  PANDOCR_MODEL_CATALOG="$MODEL"
fi
export PANDOCR_MODEL_CATALOG
PANDOCR_SKIP_WEB="${PANDOCR_SKIP_WEB:-0}"
check_model_settings "$MODEL"

echo "Selected macOS logical model: $MODEL"

if truthy "${PANDOCR_MODEL_SELECTION_CHECK_ONLY:-0}"; then
  echo "macOS model selection is valid; no services were changed."
  exit 0
fi

VENV="$(model_venv "$MODEL")"
if ! is_supported_macos_python "$VENV/bin/python"; then
  echo "The Python environment of $(model_label "$MODEL") is missing or does not work: $VENV"
  echo "Run: bash $(model_setup_script "$MODEL")"
  exit 1
fi
LAUNCHER_PYTHON="$VENV/bin/python"

acquire_launcher_lock

if [[ "$PANDOCR_SKIP_WEB" != 1 ]]; then
  # shellcheck source=scripts/macos-web.sh
  source "$ROOT_DIR/scripts/macos-web.sh"
  prepare_macos_web "$LAUNCHER_PYTHON"
fi
mkdir -p logs run

same_state() {
  # same_state NAME STATE. Compares the settings and code of what runs now.
  [[ "$(cat "run/macos-$1.state" 2>/dev/null || true)" == "$2" ]]
}

other_model_runs() {
  # A service that the selected model does not use.
  local name used
  case "$MODEL" in
    paddleocr-vl-1.8) used=" paddlex "; [[ "$PANDOCR_MACOS_BACKEND" != mlx ]] || used=" paddlex mlx-vlm " ;;
    pp-ocrv6) used=" ppocrv6 " ;;
    unlimited-ocr) used=" unlimited-ocr " ;;
    ovisocr2) used=" ovisocr2 " ;;
    hpd-parsing) used=" hpd-parsing hpd-parsing-backend " ;;
  esac
  for name in paddlex mlx-vlm ppocrv6 unlimited-ocr ovisocr2 hpd-parsing hpd-parsing-backend; do
    if [[ "$used" != *" $name "* ]] && is_expected_process "run/$name.pid" "$(expected_command "$name")"; then
      return 0
    fi
  done
  return 1
}

MODELS_STATE="$("$LAUNCHER_PYTHON" scripts/macos_services.py state models)"
MODEL_WAS_RUNNING=0
if other_model_runs; then
  echo "A non-selected macOS model is still running; stopping it before starting $MODEL."
  stop_models
elif same_state models "$MODELS_STATE"; then
  MODEL_WAS_RUNNING=1
else
  # Another version of the code, other settings, or a start that did not finish.
  stop_models
fi

# The page and the controller have secrets that the models do not need.
MODEL_ENV=(env -u PANDOCR_API_TOKEN -u PANDOCR_MODEL_CONTROLLER_TOKEN)

case "$MODEL" in
  paddleocr-vl-1.8)
    if [[ "$PANDOCR_MACOS_BACKEND" == mlx ]]; then
      "$VENV/bin/python" scripts/check-mlx-runtime.py || {
        echo "Repair the MLX environment with: INSTALL_MLX_VLM=1 bash scripts/setup-macos.sh"
        exit 1
      }
      start_service mlx-vlm "MLX-VLM service" "$MLX_HOST" "$MLX_PORT" MLX_PORT /v1/models \
        "${MODEL_ENV[@]}" "$VENV/bin/python" scripts/macos_mlx_vlm_server.py \
        --host "$MLX_HOST" --port "$MLX_PORT" --model "$MLX_MODEL"
    fi
    if [[ -z "${PADDLEX_PIPELINE:-}" ]]; then
      PADDLEX_PIPELINE="run/pipeline_config_macos.generated.yaml"
      "$VENV/bin/python" scripts/macos_services.py pipeline \
        pipeline_config_macos_mlx.template.yaml "$PADDLEX_PIPELINE" "$PANDOCR_MACOS_BACKEND"
    fi
    start_service paddlex "PaddleOCR-VL service" "$PADDLEX_HOST" "$PADDLEX_PORT" PADDLEX_PORT /health \
      "${MODEL_ENV[@]}" "$VENV/bin/python" -m paddlex --serve --pipeline "$PADDLEX_PIPELINE" --device cpu \
      --host "$PADDLEX_HOST" --port "$PADDLEX_PORT"
    ;;
  pp-ocrv6)
    start_service ppocrv6 "PP-OCRv6 service" "$PADDLE_OCR_HOST" "$PADDLE_OCR_PORT" PADDLE_OCR_PORT /health \
      "${MODEL_ENV[@]}" "$VENV/bin/python" -m paddlex --serve --pipeline pipeline_config_ocr_v6.yaml --device cpu \
      --host "$PADDLE_OCR_HOST" --port "$PADDLE_OCR_PORT"
    ;;
  unlimited-ocr)
    mkdir -p "$UNLIMITED_OCR_HF_HOME"
    start_service unlimited-ocr "Unlimited-OCR-2 adapter" \
      "$UNLIMITED_OCR_HOST" "$UNLIMITED_OCR_API_PORT" UNLIMITED_OCR_API_PORT /health \
      "${MODEL_ENV[@]}" HF_HOME="$UNLIMITED_OCR_HF_HOME" HF_HUB_DISABLE_XET="$UNLIMITED_OCR_DISABLE_XET" \
      HF_HUB_DOWNLOAD_TIMEOUT="$UNLIMITED_OCR_HF_HUB_DOWNLOAD_TIMEOUT" \
      HF_HUB_ETAG_TIMEOUT="$UNLIMITED_OCR_HF_HUB_ETAG_TIMEOUT" \
      "$VENV/bin/python" -m uvicorn unlimited_ocr_adapter:app \
      --host "$UNLIMITED_OCR_HOST" --port "$UNLIMITED_OCR_API_PORT"
    ;;
  hpd-parsing)
    mkdir -p "$HPD_PARSING_HF_HOME"
    HPD_ENV=("${MODEL_ENV[@]}" HF_HOME="$HPD_PARSING_HF_HOME" HPD_PARSING_BACKEND=transformers-mps
             HPD_PARSING_SERVER_URL="$(service_url "$HPD_PARSING_HOST" "$HPD_PARSING_BACKEND_PORT" "")")
    start_service hpd-parsing-backend "HPD-Parsing backend" \
      "$HPD_PARSING_HOST" "$HPD_PARSING_BACKEND_PORT" HPD_PARSING_BACKEND_PORT /health \
      "${HPD_ENV[@]}" "$VENV/bin/python" -m uvicorn hpd_parsing_macos_server:app \
      --host "$HPD_PARSING_HOST" --port "$HPD_PARSING_BACKEND_PORT"
    start_service hpd-parsing "HPD-Parsing adapter" \
      "$HPD_PARSING_HOST" "$HPD_PARSING_API_PORT" HPD_PARSING_API_PORT /health \
      "${HPD_ENV[@]}" "$VENV/bin/python" -m uvicorn hpd_parsing_adapter:app \
      --host "$HPD_PARSING_HOST" --port "$HPD_PARSING_API_PORT"
    ;;
  ovisocr2)
    mkdir -p "$OVISOCR2_HF_HOME"
    start_service ovisocr2 "OvisOCR3 adapter" "$OVISOCR2_HOST" "$OVISOCR2_API_PORT" OVISOCR2_API_PORT /health \
      "${MODEL_ENV[@]}" HF_HOME="$OVISOCR2_HF_HOME" "$VENV/bin/python" -m uvicorn ovisocr2_adapter:app \
      --host "$OVISOCR2_HOST" --port "$OVISOCR2_API_PORT"
    ;;
esac
printf '%s\n' "$MODELS_STATE" > run/macos-models.state

if [[ "$PANDOCR_SKIP_WEB" == 1 ]]; then
  echo "Keeping existing PaddleOCR Local WebUI while switching models."
else
  export PANDOCR_MODEL_CONTROL="${PANDOCR_MODEL_CONTROL:-none}"
  LAUNCHER_PYTHON="$PANDOCR_WEB_PYTHON"
  WEB_STATE="$("$PANDOCR_WEB_PYTHON" scripts/macos_services.py state web)"
  # The page starts with the model of this start. It follows a later change of the
  # model by itself, so it goes on running when that model is selected here.
  if ! same_state web "$WEB_STATE" || ((MODEL_WAS_RUNNING == 0)); then
    stop_service pandocr-web "PaddleOCR Local Web service"
  fi
  start_service pandocr-web "PaddleOCR Local Web service" "$PANDOCR_HOST" "$PANDOCR_PORT" PANDOCR_PORT /healthz \
    "$PANDOCR_WEB_PYTHON" server.py
  printf '%s\n' "$WEB_STATE" > run/macos-web.state
fi

echo "PaddleOCR Local model is ready."
echo "$(model_label "$MODEL") API: $(model_health_url "$MODEL")"
if [[ "$PANDOCR_SKIP_WEB" != 1 ]]; then
  echo "WebUI: $(service_url "$PANDOCR_HOST" "$PANDOCR_PORT" /)"
fi
