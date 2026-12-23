#!/usr/bin/env bash

set -euo pipefail

PANDOCR_HOST="${PANDOCR_HOST:-127.0.0.1}"
PANDOCR_PORT="${PANDOCR_PORT:-8000}"
PADDLEX_HOST="${PADDLEX_HOST:-127.0.0.1}"
PADDLEX_PORT="${PADDLEX_PORT:-8081}"
PADDLE_OCR_HOST="${PADDLE_OCR_HOST:-127.0.0.1}"
PADDLE_OCR_PORT="${PADDLE_OCR_PORT:-8082}"
PANDOCR_ENABLE_HPD_PARSING="${PANDOCR_ENABLE_HPD_PARSING:-0}"
PANDOCR_ENABLE_OVISOCR2="${PANDOCR_ENABLE_OVISOCR2:-0}"
PANDOCR_ENABLE_PADDLEOCR_VL="${PANDOCR_ENABLE_PADDLEOCR_VL:-1}"
PANDOCR_ENABLE_PPOCRV6="${PANDOCR_ENABLE_PPOCRV6:-0}"
PANDOCR_ENABLE_UNLIMITED_OCR="${PANDOCR_ENABLE_UNLIMITED_OCR:-0}"
HPD_PARSING_HOST="${HPD_PARSING_HOST:-127.0.0.1}"
HPD_PARSING_API_PORT="${HPD_PARSING_API_PORT:-8085}"
OVISOCR2_HOST="${OVISOCR2_HOST:-127.0.0.1}"
OVISOCR2_API_PORT="${OVISOCR2_API_PORT:-8084}"
UNLIMITED_OCR_HOST="${UNLIMITED_OCR_HOST:-127.0.0.1}"
UNLIMITED_OCR_API_PORT="${UNLIMITED_OCR_API_PORT:-8083}"
PANDOCR_MACOS_BACKEND="${PANDOCR_MACOS_BACKEND:-native}"
MLX_HOST="${MLX_HOST:-127.0.0.1}"
MLX_PORT="${MLX_PORT:-8111}"

truthy() {
  case "${1:-}" in
    1|true|TRUE|yes|YES|y|Y|on|ON) return 0 ;;
    *) return 1 ;;
  esac
}

echo "Testing PaddleOCR Local WebUI..."
curl -fsS "http://${PANDOCR_HOST}:${PANDOCR_PORT}/" >/dev/null
echo "WebUI OK"

echo "Testing model endpoint..."
PANDOCR_WEB_PYTHON="${PANDOCR_WEB_PYTHON:-${PANDOCR_WEB_MACOS_VENV:-.venv-web-macos}/bin/python}"
if [[ ! -x "$PANDOCR_WEB_PYTHON" ]]; then
  PANDOCR_WEB_PYTHON="${PYTHON_BIN:-python3}"
fi
"$PANDOCR_WEB_PYTHON" - "$PANDOCR_HOST" "$PANDOCR_PORT" \
  "$PANDOCR_ENABLE_PADDLEOCR_VL" "$PANDOCR_ENABLE_PPOCRV6" "$PANDOCR_ENABLE_UNLIMITED_OCR" \
  "$PANDOCR_ENABLE_HPD_PARSING" "$PANDOCR_ENABLE_OVISOCR2" <<'PY'
import json
import os
import sys
import urllib.request

host, port, *enabled = sys.argv[1:]
request = urllib.request.Request(f"http://{host}:{port}/api/models")
if token := os.environ.get("PANDOCR_API_TOKEN"):
    request.add_header("Authorization", f"Bearer {token}")
with urllib.request.urlopen(request, timeout=10) as response:
    payload = json.load(response)
ids = {item.get("id") for item in payload.get("data", [])}
models = [
    ("paddleocr-vl-1.8", "PaddleOCR-VL"), ("pp-ocrv6", "PP-OCRv6"),
    ("unlimited-ocr", "Unlimited-OCR-2"), ("hpd-parsing", "HPD-Parsing"), ("ovisocr2", "OvisOCR3"),
]
for (model_id, label), flag in zip(models, enabled, strict=True):
    if flag.lower() in {"1", "true", "yes", "on", "y"} and model_id not in ids:
        raise SystemExit(f"{label} is missing from /api/models")
print("WebUI model catalog OK")
PY

if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL"; then
  echo "Testing PaddleOCR-VL API health..."
  curl -fsS "http://${PADDLEX_HOST}:${PADDLEX_PORT}/health"
  echo
fi

if truthy "$PANDOCR_ENABLE_PPOCRV6"; then
  echo "Testing PP-OCRv6 API health..."
  curl -fsS "http://${PADDLE_OCR_HOST}:${PADDLE_OCR_PORT}/health"
  echo
fi

if truthy "$PANDOCR_ENABLE_UNLIMITED_OCR"; then
  echo "Testing Unlimited-OCR-2 adapter health..."
  curl -fsS "http://${UNLIMITED_OCR_HOST}:${UNLIMITED_OCR_API_PORT}/health"
  echo

fi

if truthy "$PANDOCR_ENABLE_PADDLEOCR_VL" && [[ "$PANDOCR_MACOS_BACKEND" == "mlx" ]]; then
  echo "Testing MLX-VLM model endpoint..."
  curl -fsS "http://${MLX_HOST}:${MLX_PORT}/v1/models"
  echo
fi

if truthy "$PANDOCR_ENABLE_HPD_PARSING"; then
  echo "Testing HPD-Parsing adapter health..."
  curl -fsS "http://${HPD_PARSING_HOST}:${HPD_PARSING_API_PORT}/health"
  echo

fi

if truthy "$PANDOCR_ENABLE_OVISOCR2"; then
  echo "Testing OvisOCR3 adapter health..."
  curl -fsS "http://${OVISOCR2_HOST}:${OVISOCR2_API_PORT}/health"
  echo

fi

echo "macOS services OK"
