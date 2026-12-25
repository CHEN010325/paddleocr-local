#!/bin/bash
# The former name of macos-ovisocr3-one-click.command.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$ROOT_DIR/scripts/macos-one-click.sh" --model ovisocr3 "$@"
