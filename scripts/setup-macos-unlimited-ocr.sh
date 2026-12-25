#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# shellcheck source=scripts/macos-python.sh
source "$ROOT_DIR/scripts/macos-python.sh"
require_apple_silicon "Unlimited-OCR-2"

VENV_DIR="${UNLIMITED_OCR_MACOS_VENV:-.venv-unlimited-ocr-macos}"
prepare_macos_venv "$VENV_DIR"
PYTHON="$VENV_DIR/bin/python"

"$PYTHON" -m pip install --upgrade pip setuptools wheel
"$PYTHON" -m pip install -r requirements-macos-unlimited-ocr.txt
"$PYTHON" -m pip check
"$PYTHON" scripts/check-mlx-runtime.py --model unlimited-ocr
"$PYTHON" -c 'import torch; print("PyTorch", torch.__version__, "MPS available:", torch.backends.mps.is_available())'

echo "macOS Unlimited-OCR-2 setup complete."
echo "Start with: PANDOCR_ACTIVE_MODEL_ON_START=unlimited-ocr bash scripts/start-macos.sh"
