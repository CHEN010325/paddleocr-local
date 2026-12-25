# shellcheck shell=bash
# Shared by build.sh, deploy.sh, test-connection.sh and scripts/compose.sh.
# Nothing runs when it is sourced. scripts/deployment-common.ps1 is its counterpart.

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_MINIMUM="2.32.2"
SUPPORT_SERVICES=(pandocr-controller pandocr-office-converter pandocr-web)
MODEL_SERVICES=(
    "paddleocr-vlm-server paddleocr-vl-api"
    "paddleocr-ocr-api"
    "unlimited-ocr-sglang unlimited-ocr-api"
    "ovisocr2-api"
    "hpd-parsing-server hpd-parsing-api"
    "navidc-ocr-api"
)
PULLED_SERVICES=" paddleocr-vlm-server paddleocr-vl-api hpd-parsing-server "
ENV_FILES=()
COMPOSE=()

fail() { printf '[FAILED] %s\n' "$*" >&2; exit 1; }
note() { printf '[OK] %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*" >&2; }

env_file_value() {
    # The last entry of a key wins, as it does in Compose.
    local key="$1" line value=""
    shift
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?"$key"[[:space:]]*=[[:space:]]*(.*)$ ]] || continue
        value="${BASH_REMATCH[2]}"
        value="${value%"${value##*[![:space:]]}"}"
        if [[ "$value" =~ ^\"(.*)\"$ || "$value" =~ ^\'(.*)\'$ ]]; then value="${BASH_REMATCH[1]}"; fi
    done < <(cat -- "$@")
    printf '%s' "$value"
}

setting() {
    # setting KEY DEFAULT: shell variables win over the files, and empty means unset.
    local value="${!1:-}"
    [[ -n "$value" ]] || value="$(env_file_value "$1" "${ENV_FILES[@]}")"
    printf '%s' "${value:-${2:-}}"
}

web_url() { printf 'http://localhost:%s' "$(setting PANDOCR_WEB_PORT 8000)"; }

container_label() {
    docker inspect --type container --format "{{index .Config.Labels \"$2\"}}" "$1" 2>/dev/null
}

select_env_file() {
    # A file that the user names, or the one that the present deployment uses,
    # or the one of the two templates that fits the GPU.
    local requested="${1:-${PANDOCR_ENV_FILE:-}}" used capability suffix
    if [[ -n "$requested" ]]; then
        [[ "$requested" == /* ]] || requested="$REPO_ROOT/$requested"
        [[ -f "$requested" ]] || fail "Environment file not found: $requested"
        printf '%s' "$requested"
        return
    fi
    used="$(container_label pandocr-web com.docker.compose.project.environment_file || true)"
    used="${used%%,*}"
    if [[ "$used" == "$REPO_ROOT"/* && -f "$used" ]]; then
        printf '%s' "$used"
        return
    fi
    used="$REPO_ROOT/env.txt"
    capability="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -n 1 || true)"
    capability="${capability%%.*}"
    if [[ ! "$capability" =~ ^[0-9]+$ ]]; then
        printf '%s' "$used"
        return
    fi
    # Blackwell needs the sm120 images, and they do not fit other GPUs.
    suffix="$(env_file_value API_IMAGE_TAG_SUFFIX "$used")"
    if [[ "$suffix" == *sm120* ]] && ((capability < 12)); then
        used="$REPO_ROOT/env.docker"
    elif [[ "$suffix" != *sm120* ]] && ((capability >= 12)); then
        fail "env.txt selects images without support for this GPU (RTX 50 / Blackwell). Restore the sm120 API_IMAGE_* lines from the repository, or name another file."
    fi
    printf '%s' "$used"
}

init_compose() {
    # init_compose [environment file]
    local base runtime
    command -v docker >/dev/null || fail "docker was not found. Install Docker Engine or Docker Desktop."
    docker info >/dev/null 2>&1 || fail "Docker is not running, or this user may not use it."
    base="$(select_env_file "${1:-}")" || exit 1
    runtime="$(bash "$REPO_ROOT/scripts/prepare-runtime-env.sh" "$base" "$REPO_ROOT/tmp/pandocr-runtime.env")" || exit 1
    unset PANDOCR_MODEL_CONTROLLER_TOKEN
    ENV_FILES=("$base" "$runtime")
    COMPOSE=(docker compose --env-file "$base" --env-file "$runtime" --profile "*")
}

require_compose_version() {
    local version
    version="$(docker compose version --short 2>/dev/null)" || fail "Docker Compose was not found. Install its plugin, version $COMPOSE_MINIMUM or newer."
    version="${version#v}"
    [[ "$(printf '%s\n%s\n' "$COMPOSE_MINIMUM" "${version%%-*}" | sort -V | head -n 1)" == "$COMPOSE_MINIMUM" ]] \
        || fail "Docker Compose $version is too old. Version $COMPOSE_MINIMUM or newer is required."
}

deployed_services() {
    # The web services, with the models that have containers or the default selection.
    local names services=() group backend
    names="$(docker ps --all --format '{{.Names}}')"
    for group in "${MODEL_SERVICES[@]}"; do
        if grep -qxF -- "${group##* }" <<<"$names"; then services+=("$group"); fi
    done
    if ((${#services[@]} == 0)); then
        services=("${MODEL_SERVICES[0]}" "${MODEL_SERVICES[1]}" "${MODEL_SERVICES[5]}")
    fi
    backend="$(setting UNLIMITED_OCR_BACKEND transformers)"
    # shellcheck disable=SC2086
    printf '%s\n' "${SUPPORT_SERVICES[@]}" ${services[*]} | { [[ "$backend" == sglang ]] && cat || grep -vxF unlimited-ocr-sglang; }
}

remove_stale_containers() {
    # Containers have fixed names, so those of a copy of this project in another
    # folder, or of a version that set no labels, block new ones. They hold no
    # data: documents, settings and models are in folders on the host.
    local project name owner service folder image
    project="${COMPOSE_PROJECT_NAME:-$(sed -n 's/^name:[[:space:]]*\([^[:space:]]*\).*/\1/p' "$REPO_ROOT/docker-compose.yml")}"
    # shellcheck disable=SC2048
    for name in "${SUPPORT_SERVICES[@]}" ${MODEL_SERVICES[*]}; do
        image="$(docker inspect --type container --format '{{.Config.Image}}' "$name" 2>/dev/null)" || continue
        owner="$(container_label "$name" com.docker.compose.project)"
        [[ "$owner" != "$project" ]] || continue
        service="$(container_label "$name" com.docker.compose.service)"
        folder="$(container_label "$name" com.docker.compose.project.working_dir)"
        if [[ -n "$owner" ]]; then
            [[ "$service" == "$name" ]]
        else
            [[ "$image" =~ pandocr|paddleocr|hpd-parsing|unlimited-ocr|ovisocr|navidc ]]
        fi || fail "A container named $name exists, but it does not belong to PaddleOCR Local (image $image). Rename or remove it first."
        warn "Removing the container $name of an earlier deployment${folder:+ in $folder}."
        if [[ "$name" == pandocr-web && -n "$folder" && "$folder" != "$REPO_ROOT" ]]; then
            warn "Its documents stay in $folder/data. Copy that folder to $REPO_ROOT/data to see them here."
        fi
        docker rm --force "$name" >/dev/null
    done
}

runtime_status() {
    # Asks inside the container, which knows the API token.
    "${COMPOSE[@]}" exec -T pandocr-web python - "$@" <"$REPO_ROOT/scripts/runtime-status.py"
}
