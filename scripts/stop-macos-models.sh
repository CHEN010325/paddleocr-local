#!/usr/bin/env bash
set -euo pipefail

# Use the same process check and shutdown deadline as a full stop.
exec bash "$(dirname "${BASH_SOURCE[0]}")/stop-macos.sh" models
