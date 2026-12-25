#!/usr/bin/env bash

set -euo pipefail

# Kept for existing shortcuts. It uses the same launcher as every other model,
# so OvisOCR3 can never start beside another one.
for flag in PADDLEOCR_VL PPOCRV6 UNLIMITED_OCR HPD_PARSING OVISOCR2; do unset "PANDOCR_ENABLE_$flag"; done
export PANDOCR_ACTIVE_MODEL_ON_START=ovisocr2
export PANDOCR_MODEL_CATALOG=ovisocr2

exec bash "$(dirname "${BASH_SOURCE[0]}")/start-macos.sh"
