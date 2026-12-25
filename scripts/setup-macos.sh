#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# shellcheck source=scripts/macos-python.sh
source "$ROOT_DIR/scripts/macos-python.sh"
require_apple_silicon "PaddleOCR-VL"

VENV_DIR="${PANDOCR_MACOS_VENV:-.venv-macos}"
PADDLEPADDLE_VERSION="${PADDLEPADDLE_VERSION:-3.3.0}"
INSTALL_MLX_VLM="${INSTALL_MLX_VLM:-false}"

prepare_macos_venv "$VENV_DIR"
PYTHON="$VENV_DIR/bin/python"

"$PYTHON" -m pip install --upgrade pip setuptools wheel
"$PYTHON" -m pip install "paddlepaddle==${PADDLEPADDLE_VERSION}" -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
if [[ "$INSTALL_MLX_VLM" == "1" || "$INSTALL_MLX_VLM" == "true" || "$INSTALL_MLX_VLM" == "yes" ]]; then
  "$PYTHON" -m pip install -r requirements-macos.txt -r requirements-macos-mlx.txt
  PANDOCR_MACOS_BACKEND=mlx "$PYTHON" scripts/check-mlx-runtime.py --model paddleocr-vl-1.8
else
  "$PYTHON" -m pip install -r requirements-macos.txt
  PANDOCR_MACOS_BACKEND=native "$PYTHON" scripts/check-mlx-runtime.py --model paddleocr-vl-1.8
fi
"$PYTHON" -m pip check
"$PYTHON" -c 'import paddle; paddle.utils.run_check()'

echo "macOS setup complete."
echo "Start with: bash scripts/start-macos.sh"
echo "For MLX-VLM acceleration, run: INSTALL_MLX_VLM=1 bash scripts/setup-macos.sh"
