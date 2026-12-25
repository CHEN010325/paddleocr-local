#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -n "${PYTHON_BIN:-}" ]]; then
  PYTHON="$PYTHON_BIN"
elif [[ -x ".venv-macos/bin/python" ]]; then
  PYTHON=".venv-macos/bin/python"
else
  PYTHON="python3"
fi

"$PYTHON" -m coverage erase
"$PYTHON" -m pytest -q -n auto --cov --cov-report= --durations=10
"$PYTHON" -m coverage report \
  --show-missing \
  --fail-under=95

# Enforce the same branch-aware floor on each application module, including
# new adapters. The pinned upstream renderer is excluded in .coveragerc.
for module in ./*.py scripts/check-mlx-runtime.py scripts/ocr_smoke.py; do
  [[ "$module" == "./ovisocr3_reference.py" ]] && continue
  printf '%s ' "$module"
  "$PYTHON" -m coverage report --format=total --fail-under=95 "$module"
done

npm run coverage:frontend
