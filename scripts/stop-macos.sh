#!/usr/bin/env bash
# stop-macos.sh [all|models|web|controller]

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# shellcheck source=scripts/macos-process.sh
source "$ROOT_DIR/scripts/macos-process.sh"

case "${1:-all}" in
  all)
    # Nothing may start a model again while everything is being stopped.
    acquire_launcher_lock "take over"
    stop_service macos-controller "macOS model controller"
    stop_service pandocr-web "PaddleOCR Local Web service"
    rm -f run/macos-web.state run/macos-controller.state
    stop_models
    echo "The macOS services are stopped."
    ;;
  models)
    acquire_launcher_lock
    stop_models
    ;;
  web)
    acquire_launcher_lock
    stop_service pandocr-web "PaddleOCR Local Web service"
    ;;
  controller)
    acquire_launcher_lock
    stop_service macos-controller "macOS model controller"
    ;;
  *)
    echo "Usage: stop-macos.sh [all|models|web|controller]" >&2
    exit 2
    ;;
esac
