#!/usr/bin/env bash
# Build or pull the images. Usage: ./build.sh [environment file]
set -euo pipefail
# shellcheck source=scripts/deployment-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/scripts/deployment-common.sh"
cd -- "$REPO_ROOT"

init_compose "${1:-}"
require_compose_version
note "Settings: ${ENV_FILES[0]}"

pulled=() built=()
while read -r service; do
    if [[ "$PULLED_SERVICES" == *" $service "* ]]; then
        pulled+=("$service")
    elif [[ "$service" != pandocr-controller ]]; then  # Uses the image of the WebUI.
        built+=("$service")
    fi
done < <(deployed_services)

if ((${#pulled[@]})); then
    echo "Pulling: ${pulled[*]}"
    "${COMPOSE[@]}" pull "${pulled[@]}"
fi
echo "Building: ${built[*]}"
"${COMPOSE[@]}" build "${built[@]}"
note "Build complete. Next: ./deploy.sh"
