#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# The one-click installation uses MLX unless something else is asked for.
export PANDOCR_MACOS_BACKEND="${PANDOCR_MACOS_BACKEND:-mlx}"
# shellcheck source=scripts/macos-settings.sh
source "$ROOT_DIR/scripts/macos-settings.sh"
# shellcheck source=scripts/macos-process.sh
source "$ROOT_DIR/scripts/macos-process.sh"
# shellcheck source=scripts/macos-python.sh
source "$ROOT_DIR/scripts/macos-python.sh"
# shellcheck source=scripts/macos-web.sh
source "$ROOT_DIR/scripts/macos-web.sh"

CONTROLLER_TOKEN_FILE="run/macos-controller.token"
WEB_URL="$(service_url "$PANDOCR_HOST" "$PANDOCR_PORT" "")"

usage() {
  echo "Usage: ./macos-one-click.command [--model MODEL] [--no-open] [--force-setup] [--dry-run]"
  echo "Models: paddleocr-vl-1.8, pp-ocrv6, unlimited-ocr, ovisocr3, hpd-parsing"
  echo "--force-setup makes the Python environments again."
}

step() {
  printf "\n==> %s\n" "$1"
}

on_exit() {
  local exit_code=$?
  rm -rf "${OWN_LOCK:-}"
  if ((exit_code != 0)); then
    printf "\nPaddleOCR Local macOS one-click deployment failed.\n"
    printf "The logs of the services are in %s/logs. Check the computer with: bash scripts/doctor.sh\n" "$ROOT_DIR"
  fi
}

choose_model() {
  local answer="$1"
  if [[ -z "$answer" && -t 0 ]]; then
    printf "\nChoose one model to install and start:\n" >&2
    printf "  1) PaddleOCR-VL 1.8  Document parsing (MLX)\n" >&2
    printf "  2) PP-OCRv6          Text recognition\n" >&2
    printf "  3) Unlimited-OCR-2   Long-document parsing (Transformers/MPS)\n" >&2
    printf "  4) OvisOCR3          Document parsing (MLX, Transformers fallback)\n" >&2
    printf "  5) HPD-Parsing       Document parsing (Transformers/MPS)\n\n" >&2
    read -r -p "Select a model [1]: " answer
  fi
  resolve_model_id "${answer:-1}"
}

ensure_python_available() {
  local selected_python
  if ! selected_python="$(find_supported_macos_python "$(model_venv "$MODEL")/bin/python" \
      "$PANDOCR_MACOS_VENV/bin/python" "$UNLIMITED_OCR_MACOS_VENV/bin/python" \
      "$OVISOCR2_MACOS_VENV/bin/python" "$HPD_PARSING_MACOS_VENV/bin/python")"; then
    if [[ -n "${PYTHON_BIN:-}" ]]; then return 1; fi
    if ! install_supported_macos_python || ! selected_python="$(find_supported_macos_python)"; then
      echo "Python 3.12 or 3.13 was not found. Python 3.14 is not currently supported."
      echo "Install Homebrew from https://brew.sh and run this again, or install Python 3.13 yourself."
      return 1
    fi
  fi
  export PYTHON_BIN="$selected_python"
}

install_model() {
  local venv setup install_mlx=0
  venv="$(model_venv "$MODEL")"
  setup="$(model_setup_script "$MODEL")"
  if [[ "$PANDOCR_ONE_CLICK_FORCE_SETUP" != 1 ]] && is_supported_macos_python "$venv/bin/python" &&
     "$venv/bin/python" scripts/check-mlx-runtime.py --model "$MODEL" >/dev/null 2>&1; then
    step "$(model_label "$MODEL") dependencies are already installed"
    return 0
  fi
  step "Installing $(model_label "$MODEL") dependencies"
  if [[ "$MODEL" == paddleocr-vl-1.8 && "$PANDOCR_MACOS_BACKEND" == mlx ]]; then install_mlx=1; fi
  INSTALL_MLX_VLM="$install_mlx" bash "$setup"
}

start_controller() {
  local state
  if [[ -z "${PANDOCR_MODEL_CONTROLLER_TOKEN:-}" ]]; then
    PANDOCR_MODEL_CONTROLLER_TOKEN="$(cat "$CONTROLLER_TOKEN_FILE" 2>/dev/null || true)"
  fi
  if [[ -z "$PANDOCR_MODEL_CONTROLLER_TOKEN" ]]; then
    PANDOCR_MODEL_CONTROLLER_TOKEN="$("$PANDOCR_WEB_PYTHON" -c 'import secrets; print(secrets.token_hex(32))')"
  fi
  export PANDOCR_MODEL_CONTROLLER_TOKEN
  export PANDOCR_MODEL_CONTROL=remote
  export PANDOCR_MODEL_CONTROLLER_URL="http://127.0.0.1:${PANDOCR_MACOS_CONTROLLER_PORT}"
  (umask 077; printf '%s' "$PANDOCR_MODEL_CONTROLLER_TOKEN" > "$CONTROLLER_TOKEN_FILE")
  chmod 600 "$CONTROLLER_TOKEN_FILE"

  # The controller gives its own settings to each model that it starts, so it is
  # started again when any of them, or its code, changed.
  LAUNCHER_PYTHON="$PANDOCR_WEB_PYTHON"
  state="$("$PANDOCR_WEB_PYTHON" scripts/macos_services.py state controller)"
  if [[ "$(cat run/macos-controller.state 2>/dev/null || true)" != "$state" ]]; then
    stop_service macos-controller "macOS model controller"
  fi
  SERVICE_TIMEOUT=30 PROBE_HEADER="X-Pandocr-Controller-Token: $PANDOCR_MODEL_CONTROLLER_TOKEN" \
    start_service macos-controller "macOS model controller" 127.0.0.1 "$PANDOCR_MACOS_CONTROLLER_PORT" \
    PANDOCR_MACOS_CONTROLLER_PORT /health \
    env -u SERVICE_TIMEOUT -u PROBE_HEADER PANDOCR_MODEL_CONTROL=none "$PANDOCR_WEB_PYTHON" -m uvicorn macos_controller:app \
    --host 127.0.0.1 --port "$PANDOCR_MACOS_CONTROLLER_PORT"
  printf '%s\n' "$state" > run/macos-controller.state
}

main() {
  local requested_model="${PANDOCR_MODEL:-}" dry_run="${PANDOCR_DRY_RUN:-0}" flag
  PANDOCR_OPEN_BROWSER="${PANDOCR_OPEN_BROWSER:-1}"
  export PANDOCR_ONE_CLICK_FORCE_SETUP="${PANDOCR_ONE_CLICK_FORCE_SETUP:-0}"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --model|-m)
        [[ $# -ge 2 ]] || { echo "$1 requires a model value."; exit 2; }
        requested_model="$2"
        shift
        ;;
      --no-open) PANDOCR_OPEN_BROWSER=0 ;;
      --force-setup) PANDOCR_ONE_CLICK_FORCE_SETUP=1 ;;
      --dry-run) dry_run=1 ;;
      --help|-h) usage; exit 0 ;;
      *) echo "Unknown option: $1"; usage; exit 2 ;;
    esac
    shift
  done
  if truthy "$PANDOCR_ONE_CLICK_FORCE_SETUP"; then PANDOCR_ONE_CLICK_FORCE_SETUP=1; fi

  MODEL="$(choose_model "$requested_model")"
  # The selection of this script replaces flags that the shell may still have.
  for flag in PADDLEOCR_VL PPOCRV6 UNLIMITED_OCR HPD_PARSING OVISOCR2; do unset "PANDOCR_ENABLE_$flag"; done
  export PANDOCR_ACTIVE_MODEL_ON_START="$MODEL"
  export PANDOCR_MODEL_CATALOG="paddleocr-vl-1.8,pp-ocrv6,unlimited-ocr,ovisocr2,hpd-parsing"
  require_apple_silicon "This one-click installer"
  check_model_settings "$MODEL"

  step "PaddleOCR Local macOS one-click deployment"
  echo "Backend: $PANDOCR_MACOS_BACKEND"
  echo "Selected model: $MODEL"
  if [[ "$MODEL" == ovisocr2 ]]; then echo "OvisOCR3 backend: $OVISOCR2_BACKEND"; fi
  echo "WebUI: $WEB_URL"
  if truthy "$dry_run"; then
    echo "Dry run: no dependencies installed and no services changed."
    return 0
  fi

  acquire_launcher_lock
  OWN_LOCK="$LAUNCHER_LOCK"
  trap on_exit EXIT

  ensure_python_available
  prepare_macos_web "$PYTHON_BIN"
  install_model
  step "Starting PaddleOCR Local services"
  start_controller
  bash scripts/start-macos.sh
  step "Checking service health"
  bash scripts/test-macos.sh

  if truthy "$PANDOCR_OPEN_BROWSER" && command -v open >/dev/null 2>&1; then
    step "Opening PaddleOCR Local in your browser"
    open "$WEB_URL"
  fi
  printf "\nPaddleOCR Local is ready: %s\n" "$WEB_URL"
  printf "Stop services with: make mac-down\n"
}

main "$@"
