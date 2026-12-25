#!/usr/bin/env bash
# Docker Compose with the settings of the present deployment, for example:
#   bash scripts/compose.sh logs -f pandocr-web
set -euo pipefail
# shellcheck source=scripts/deployment-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/deployment-common.sh"
cd -- "$REPO_ROOT"
init_compose
exec "${COMPOSE[@]}" "$@"
