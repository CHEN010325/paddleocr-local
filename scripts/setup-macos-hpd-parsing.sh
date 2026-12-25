#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# shellcheck source=scripts/macos-python.sh
source "$ROOT_DIR/scripts/macos-python.sh"
require_apple_silicon "HPD-Parsing"

VENV_DIR="${HPD_PARSING_MACOS_VENV:-.venv-hpd-parsing-macos}"
prepare_macos_venv "$VENV_DIR"
PYTHON="$VENV_DIR/bin/python"

"$PYTHON" -m pip install --upgrade pip setuptools wheel
"$PYTHON" -m pip install -r requirements-macos-hpd-parsing.txt
"$PYTHON" -m pip check
"$PYTHON" scripts/check-mlx-runtime.py --model hpd-parsing
"$PYTHON" -c 'import sys, torch; sys.exit(None if torch.backends.mps.is_available() else "PyTorch MPS is not available on this Mac")'

echo "HPD-Parsing macOS environment is ready."
