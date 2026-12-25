#!/usr/bin/env bash
# Check the WebUI and the selected model. Usage: ./test-connection.sh [environment file]
set -euo pipefail
# shellcheck source=scripts/deployment-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/scripts/deployment-common.sh"
cd -- "$REPO_ROOT"

init_compose "${1:-}"
note "Settings: ${ENV_FILES[0]}"
curl --fail --silent --show-error --max-time 10 --output /dev/null "$(web_url)/readyz" \
    || fail "The WebUI does not answer at $(web_url). See bash scripts/compose.sh logs pandocr-web"
note "WebUI: $(web_url)"
status=0
runtime_status --require-model || status=$?
"${COMPOSE[@]}" ps -a
((status == 0)) || fail "No model is ready."
