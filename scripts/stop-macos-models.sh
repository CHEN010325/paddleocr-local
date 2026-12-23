#!/usr/bin/env bash
set -euo pipefail

# Use the same PID verification and shutdown deadline as a full stop.
export PANDOCR_MODELS_ONLY=1
exec bash "$(dirname "${BASH_SOURCE[0]}")/stop-macos.sh"
