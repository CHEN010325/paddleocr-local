#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# shellcheck source=scripts/macos-python.sh
source "$ROOT_DIR/scripts/macos-python.sh"
require_apple_silicon "OvisOCR3"

VENV_DIR="${OVISOCR2_MACOS_VENV:-.venv-ovisocr3-macos}"
prepare_macos_venv "$VENV_DIR"
PYTHON="$VENV_DIR/bin/python"

"$PYTHON" -m pip install --upgrade pip setuptools wheel
"$PYTHON" -m pip install -r requirements-macos-ovisocr2.txt -r requirements-ovisocr3-render.txt
"$PYTHON" -m pip check
"$PYTHON" scripts/check-mlx-runtime.py --model ovisocr2
"$PYTHON" -m playwright install chromium
"$PYTHON" -c 'import sys, torch; sys.exit(None if torch.backends.mps.is_available() else "PyTorch MPS is not available on this Mac")'

echo "OvisOCR3 macOS environment is ready."
