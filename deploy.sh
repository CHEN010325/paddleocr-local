#!/usr/bin/env bash
# Create the containers and start the WebUI. Usage: ./deploy.sh [environment file]
set -euo pipefail
# shellcheck source=scripts/deployment-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/scripts/deployment-common.sh"
cd -- "$REPO_ROOT"

init_compose "${1:-}"
require_compose_version
note "Settings: ${ENV_FILES[0]}"
mapfile -t services < <(deployed_services)

remove_stale_containers
# The models are created stopped: the controller starts exactly one of them.
"${COMPOSE[@]}" up -d --no-start --force-recreate "${services[@]}"
"${COMPOSE[@]}" up -d --no-recreate --no-deps --wait --wait-timeout 180 "${SUPPORT_SERVICES[@]}"
runtime_status || fail "The WebUI is running, but the selected model cannot start. See the message above."

note "WebUI: $(web_url)"
echo "Only the selected model runs. The controller stops it and waits for its GPU memory before it starts another one."
echo "Logs: bash scripts/compose.sh logs -f pandocr-web    Stop: bash scripts/compose.sh down"
