# shellcheck shell=bash
# Settings of the macOS launchers and their defaults. Sourced, never run.
# All of them are exported, so the launchers, the controller and the services
# read the same environment and each default is written down only here.
# Keep this file compatible with the Bash 3.2 that ships with macOS.

setting() {
  # setting NAME DEFAULT
  eval "export $1=\"\${$1:-\$2}\""
}

truthy() {
  case "${1:-}" in
    1|true|TRUE|True|yes|YES|Yes|y|Y|on|ON|On) return 0 ;;
    *) return 1 ;;
  esac
}

resolve_model_id() {
  case "$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" in
    1|vl|paddleocr-vl|paddleocr-vl-1.6|paddleocr-vl-1.8|paddleocrvl) echo "paddleocr-vl-1.8" ;;
    2|ppocr|ppocrv6|pp-ocrv6|ocr) echo "pp-ocrv6" ;;
    3|unlimited|unlimited-ocr|unlimited-ocr-2|uow) echo "unlimited-ocr" ;;
    4|ovis|ovisocr|ovisocr2|ovis-ocr2|ovisocr3|ovis-ocr3) echo "ovisocr2" ;;
    5|hpd|hpd-parsing|hpdocr) echo "hpd-parsing" ;;
    *)
      echo "Unsupported model: $1" >&2
      echo "Use paddleocr-vl-1.8, pp-ocrv6, unlimited-ocr, ovisocr3, or hpd-parsing." >&2
      return 1
      ;;
  esac
}

model_label() {
  case "$1" in
    paddleocr-vl-1.8) echo "PaddleOCR-VL" ;;
    pp-ocrv6) echo "PP-OCRv6" ;;
    unlimited-ocr) echo "Unlimited-OCR-2" ;;
    ovisocr2) echo "OvisOCR3" ;;
    hpd-parsing) echo "HPD-Parsing" ;;
  esac
}

check_model_settings() {
  if [[ "$1" == ovisocr2 && "$OVISOCR2_BACKEND" != mlx && "$OVISOCR2_BACKEND" != transformers ]]; then
    echo "Unsupported OVISOCR2_BACKEND on macOS: $OVISOCR2_BACKEND"
    echo "Supported values: mlx, transformers"
    return 1
  fi
}

model_venv() {
  case "$1" in
    paddleocr-vl-1.8|pp-ocrv6) echo "$PANDOCR_MACOS_VENV" ;;
    unlimited-ocr) echo "$UNLIMITED_OCR_MACOS_VENV" ;;
    ovisocr2) echo "$OVISOCR2_MACOS_VENV" ;;
    hpd-parsing) echo "$HPD_PARSING_MACOS_VENV" ;;
  esac
}

model_setup_script() {
  case "$1" in
    paddleocr-vl-1.8|pp-ocrv6) echo "scripts/setup-macos.sh" ;;
    unlimited-ocr) echo "scripts/setup-macos-unlimited-ocr.sh" ;;
    ovisocr2) echo "scripts/setup-macos-ovisocr2.sh" ;;
    hpd-parsing) echo "scripts/setup-macos-hpd-parsing.sh" ;;
  esac
}

model_health_url() {
  case "$1" in
    paddleocr-vl-1.8) service_url "$PADDLEX_HOST" "$PADDLEX_PORT" /health ;;
    pp-ocrv6) service_url "$PADDLE_OCR_HOST" "$PADDLE_OCR_PORT" /health ;;
    unlimited-ocr) service_url "$UNLIMITED_OCR_HOST" "$UNLIMITED_OCR_API_PORT" /health ;;
    ovisocr2) service_url "$OVISOCR2_HOST" "$OVISOCR2_API_PORT" /health ;;
    hpd-parsing) service_url "$HPD_PARSING_HOST" "$HPD_PARSING_API_PORT" /health ;;
  esac
}

service_url() {
  # service_url HOST PORT PATH. A service that listens on all addresses is
  # reached through the local one.
  local host="$1"
  [[ "$host" != 0.0.0.0 ]] || host=127.0.0.1
  printf 'http://%s:%s%s' "$host" "$2" "$3"
}

setting PANDOCR_MACOS_VENV .venv-macos
setting UNLIMITED_OCR_MACOS_VENV .venv-unlimited-ocr-macos
setting OVISOCR2_MACOS_VENV .venv-ovisocr3-macos
setting HPD_PARSING_MACOS_VENV .venv-hpd-parsing-macos
setting PANDOCR_WEB_MACOS_VENV .venv-web-macos

setting PANDOCR_MACOS_BACKEND native
setting PADDLEX_HOST 127.0.0.1
setting PADDLEX_PORT 8081
setting MLX_HOST 127.0.0.1
setting MLX_PORT 8111
setting MLX_MODEL PaddlePaddle/PaddleOCR-VL-1.8
setting PADDLEOCR_VL_MODEL_NAME PaddleOCR-VL-1.8-0.9B
setting PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK True

setting PADDLE_OCR_HOST 127.0.0.1
setting PADDLE_OCR_PORT 8082
setting PPOCR_V6_MODEL_NAME PP-OCRv6_medium

setting UNLIMITED_OCR_HOST 127.0.0.1
setting UNLIMITED_OCR_API_PORT 8083
setting UNLIMITED_OCR_MODEL_NAME baidu/Unlimited-OCR-2
setting UNLIMITED_OCR_MODEL_REVISION 9cf077c4b206e0e2a31879df937b0b0bcba3661c
setting UNLIMITED_OCR_BACKEND transformers
setting UNLIMITED_OCR_SUPPORTED_BACKENDS transformers
setting UNLIMITED_OCR_PRELOAD 0
setting UNLIMITED_OCR_HF_HOME "$ROOT_DIR/model_cache_unlimited_ocr_macos"
setting UNLIMITED_OCR_TRANSFORMERS_DEVICE auto
setting UNLIMITED_OCR_TRANSFORMERS_DTYPE auto
setting UNLIMITED_OCR_ATTENTION_IMPLEMENTATION eager
setting UNLIMITED_OCR_DISABLE_XET 1
setting UNLIMITED_OCR_HF_HUB_DOWNLOAD_TIMEOUT "${HF_HUB_DOWNLOAD_TIMEOUT:-120}"
setting UNLIMITED_OCR_HF_HUB_ETAG_TIMEOUT "${HF_HUB_ETAG_TIMEOUT:-30}"
setting UNLIMITED_OCR_PDF_DPI 180
setting UNLIMITED_OCR_MAX_PAGES_PER_REQUEST 50
setting UNLIMITED_OCR_MAX_RENDER_PIXELS 60000000
setting UNLIMITED_OCR_MAX_TOKENS 4096
setting UNLIMITED_OCR_STREAM_HEARTBEAT_SECONDS 20
setting UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY 1
setting UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE 640
setting UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS 4096

setting OVISOCR2_HOST 127.0.0.1
setting OVISOCR2_API_PORT 8084
setting OVISOCR2_MODEL_NAME ATH-MaaS/OvisOCR3
setting OVISOCR2_MODEL_REVISION 4833d5d2afa6e769ee933f024504d67ace80a24c
# Upgrade known second-generation defaults without rewriting existing settings files.
case "$OVISOCR2_MODEL_NAME" in ATH-MaaS/OvisOCR2|AIDC-AI/OvisOCR2)
  OVISOCR2_MODEL_NAME=ATH-MaaS/OvisOCR3
  OVISOCR2_MODEL_REVISION=4833d5d2afa6e769ee933f024504d67ace80a24c ;;
esac
setting OVISOCR2_BACKEND mlx
setting OVISOCR2_HF_HOME "$ROOT_DIR/model_cache_ovisocr3_macos"
setting OVISOCR2_TRANSFORMERS_DEVICE mps
setting OVISOCR2_TRANSFORMERS_DTYPE float16
setting OVISOCR2_ATTENTION_IMPLEMENTATION eager
setting OVISOCR2_PDF_DPI 180
setting OVISOCR2_MAX_TOKENS 16384
setting OVISOCR2_MAX_PIXELS 1048576
setting OVISOCR2_RESTART_CHECK_INTERVAL 128

setting HPD_PARSING_HOST 127.0.0.1
setting HPD_PARSING_API_PORT 8085
setting HPD_PARSING_BACKEND_PORT 8118
setting HPD_PARSING_MODEL_NAME PaddlePaddle/HPD-Parsing
setting HPD_PARSING_SERVED_MODEL_NAME HPD-Parsing
setting HPD_PARSING_HF_HOME "$ROOT_DIR/model_cache_hpd_parsing_macos"
setting HPD_PARSING_MAX_TOKENS 8000
setting HPD_PARSING_DEVICE mps

setting PYTORCH_ENABLE_MPS_FALLBACK 1

setting PANDOCR_HOST 127.0.0.1
setting PANDOCR_PORT 8000
setting PANDOCR_MACOS_CONTROLLER_PORT 8001
setting PANDOCR_TASK_DATA_DIR "$ROOT_DIR/data/tasks"
setting PANDOCR_RUNTIME_SETTINGS_FILE "$ROOT_DIR/data/runtime-settings.json"
setting PANDOCR_CORS_ORIGINS "http://localhost:${PANDOCR_PORT},http://127.0.0.1:${PANDOCR_PORT}"
setting PANDOCR_MAX_UPLOAD_MB 512
setting PANDOCR_MAX_CONCURRENT_OCR 1
setting PADDLE_REQUEST_TIMEOUT 3600
setting STARTUP_TIMEOUT_SECONDS 900

case "$PANDOCR_MACOS_BACKEND" in
  native|mlx) ;;
  *)
    echo "Unsupported PANDOCR_MACOS_BACKEND: $PANDOCR_MACOS_BACKEND"
    echo "Supported values: native, mlx"
    exit 1
    ;;
esac

# Where the page and the controller find the models.
export PADDLE_SERVICE_URL PADDLE_OCR_SERVICE_URL UNLIMITED_OCR_SERVICE_URL OVISOCR2_SERVICE_URL HPD_PARSING_SERVICE_URL
PADDLE_SERVICE_URL="$(service_url "$PADDLEX_HOST" "$PADDLEX_PORT" /layout-parsing)"
PADDLE_OCR_SERVICE_URL="$(service_url "$PADDLE_OCR_HOST" "$PADDLE_OCR_PORT" /ocr)"
UNLIMITED_OCR_SERVICE_URL="$(service_url "$UNLIMITED_OCR_HOST" "$UNLIMITED_OCR_API_PORT" /ocr)"
OVISOCR2_SERVICE_URL="$(service_url "$OVISOCR2_HOST" "$OVISOCR2_API_PORT" /ocr)"
HPD_PARSING_SERVICE_URL="$(service_url "$HPD_PARSING_HOST" "$HPD_PARSING_API_PORT" /ocr)"
