#!/usr/bin/env bash
# Report what a deployment on this computer needs. Changes nothing.
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR" || exit 1

failures=0
warnings=0
pass() { printf '[OK] %s\n' "$1"; }
concern() { warnings=$((warnings + 1)); printf '[WARN] %s\n' "$1"; }
problem() { failures=$((failures + 1)); printf '[FAIL] %s\n' "$1"; }

check_service() {
  # check_service LABEL HOST PORT HEALTH_PATH
  if ! (exec 3<>"/dev/tcp/$2/$3") 2>/dev/null; then
    pass "$1: port $3 is free"
  elif curl --noproxy '*' -fsS --max-time 5 "http://$2:$3$4" >/dev/null 2>&1; then
    pass "$1: running at http://$2:$3"
  else
    concern "$1: port $3 is in use, but $4 does not answer. The service is still loading, or another program has the port."
  fi
}

check_macos() {
  # shellcheck source=scripts/macos-python.sh
  source "$ROOT_DIR/scripts/macos-python.sh"
  # shellcheck source=scripts/macos-settings.sh
  source "$ROOT_DIR/scripts/macos-settings.sh"
  local python model venv output url address

  python="$(PYTHON_BIN='' find_supported_macos_python 2>/dev/null || true)"
  if [[ -n "$python" ]]; then
    pass "Python for the models: $python ($("$python" --version 2>&1))"
  else
    problem "Python 3.12 or 3.13 not found. The one-click script installs it when Homebrew is available."
  fi

  printf '\nEnvironments\n'
  if [[ ! -x "$PANDOCR_WEB_MACOS_VENV/bin/python" ]]; then
    concern "WebUI: not installed yet. The one-click script creates it."
  elif output="$("$PANDOCR_WEB_MACOS_VENV/bin/python" -m pip check 2>&1)"; then
    pass "WebUI: $PANDOCR_WEB_MACOS_VENV"
  else
    concern "WebUI: ${output%%$'\n'*}"
  fi
  for model in paddleocr-vl-1.8 pp-ocrv6 unlimited-ocr ovisocr2 hpd-parsing; do
    venv="$(model_venv "$model")"
    if [[ ! -x "$venv/bin/python" ]]; then
      pass "$(model_label "$model"): not installed (./macos-one-click.command --model $model installs it)"
    elif output="$("$venv/bin/python" scripts/check-mlx-runtime.py --model "$model" 2>&1)"; then
      pass "$(model_label "$model"): $venv"
    else
      concern "$(model_label "$model"): ${output##*$'\n'} Run ./macos-one-click.command --model $model to repair it."
    fi
  done

  printf '\nServices\n'
  check_service "WebUI" "$(local_host "$PANDOCR_HOST")" "$PANDOCR_PORT" /healthz
  check_service "Model controller" 127.0.0.1 "$PANDOCR_MACOS_CONTROLLER_PORT" /health
  for model in paddleocr-vl-1.8 pp-ocrv6 unlimited-ocr ovisocr2 hpd-parsing; do
    url="$(model_health_url "$model")"
    address="${url#http://}"
    address="${address%%/*}"
    check_service "$(model_label "$model")" "${address%:*}" "${address##*:}" /health
  done
  check_service "MLX-VLM" "$(local_host "$MLX_HOST")" "$MLX_PORT" /v1/models
  check_service "HPD-Parsing backend" 127.0.0.1 "$HPD_PARSING_BACKEND_PORT" /health
  printf '\nStart with: ./macos-one-click.command\n'
}

local_host() { if [[ "$1" == 0.0.0.0 ]]; then echo 127.0.0.1; else echo "$1"; fi; }

check_docker() {
  # shellcheck source=scripts/deployment-common.sh
  source "$ROOT_DIR/scripts/deployment-common.sh"
  local output version file service
  if ! command -v docker >/dev/null; then
    problem "docker not found. Install Docker Desktop or Docker Engine."
  else
    if output="$(docker info --format '{{json .Runtimes}}' 2>/dev/null)"; then
      pass "Docker is running"
      if [[ "$(uname -s)" == Linux && "$output" != *nvidia* ]]; then
        concern "Docker has no NVIDIA runtime. Install the NVIDIA Container Toolkit and restart Docker."
      fi
    else
      problem "Docker is not running, or this user may not use it."
    fi
    # The shared checks end the shell with a message when something is wrong.
    if output="$(require_compose_version 2>&1)"; then
      version="$(docker compose version --short 2>/dev/null)"
      pass "Docker Compose $version"
    else
      problem "${output#\[FAILED\] }"
    fi
  fi

  if output="$(nvidia-smi --query-gpu=index,name,memory.total,memory.free,driver_version --format=csv,noheader 2>/dev/null)" && [[ -n "$output" ]]; then
    pass "GPU (index, name, memory, free memory, driver):"
    printf '     %s\n' "${output//$'\n'/$'\n'     }"
  else
    concern "No NVIDIA GPU found. Without one, use docs/cpu.md."
  fi

  if file="$(select_env_file 2>&1)"; then
    pass "Settings: $file"
    ENV_FILES=("$file")
    printf '\nServices\n'
    check_service "WebUI" 127.0.0.1 "$(setting PANDOCR_WEB_PORT 8000)" /healthz
    for service in "PaddleOCR-VL PADDLEOCR_VL_API_PORT 8081" "PP-OCRv6 PPOCR_V6_API_PORT 8082" \
                   "Unlimited-OCR-2 UNLIMITED_OCR_API_PORT 8083" "HPD-Parsing HPD_PARSING_API_PORT 8085" \
                   "NaviDC-OCR NAVIDC_OCR_API_PORT 8086"; do
      # shellcheck disable=SC2086
      set -- $service
      check_service "$1" 127.0.0.1 "$(setting "$2" "$3")" /health
    done
    check_service "OvisOCR3" 127.0.0.1 "$(setting OVISOCR3_API_PORT "$(setting OVISOCR2_API_PORT 8084)")" /health
  else
    problem "${file#\[FAILED\] }"
  fi
  printf '\nStart with: .\\windows-one-click.bat (Windows), or bash build.sh and bash deploy.sh (Linux)\n'
}

printf 'PaddleOCR Local doctor\n%s (%s %s)\n\n' "$ROOT_DIR" "$(uname -s)" "$(uname -m)"
command -v curl >/dev/null || problem "curl not found. Install it with the package manager of your system."
if [[ "$(uname -s)" == Darwin ]]; then
  if [[ "$(uname -m)" == arm64 ]]; then check_macos; else problem "macOS needs Apple Silicon. Intel Macs can use docs/cpu.md."; fi
else
  check_docker
fi
printf '\n%s failure(s), %s warning(s)\n' "$failures" "$warnings"
((failures == 0))
