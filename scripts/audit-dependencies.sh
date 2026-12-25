#!/usr/bin/env bash
# Look up known vulnerabilities of everything one installation contains.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

profile="${1:-}"
version="${2:-3.12}"
platform=x86_64-manylinux_2_39
if [[ "$profile" == mac-* ]]; then
  platform=aarch64-apple-darwin
  export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-15.0}"
fi
case "$profile" in
  web|office|hpd-adapter|cpu) requirements=("requirements-$profile.lock") ;;
  dev) requirements=(requirements-dev.txt) ;;
  mac-paddle) requirements=(requirements-macos.txt -) ;;
  mac-mlx) requirements=(requirements-macos.txt requirements-macos-mlx.txt -) ;;
  mac-ovis) requirements=(requirements-macos-ovisocr2.txt requirements-ovisocr3-render.txt) ;;
  mac-hpd) requirements=(requirements-macos-hpd-parsing.txt) ;;
  mac-unlimited) requirements=(requirements-macos-unlimited-ocr.txt) ;;
  *) echo "Usage: $0 web|office|hpd-adapter|cpu|dev|mac-paddle|mac-mlx|mac-ovis|mac-hpd|mac-unlimited [python-version]" >&2; exit 2 ;;
esac

ignored=()
while read -r id last_day reason; do
  [[ -n "$id" && "$id" != \#* ]] || continue
  if [[ "$(date -u +%F)" > "$last_day" ]]; then
    echo "The exception for $id ended on $last_day: $reason"
  else
    echo "Not reported until $last_day: $id. $reason"
    ignored+=(--ignore-vuln "$id")
  fi
done < <(tr -d '\r' <scripts/audit-exceptions.txt)

lock="$(mktemp)"
trap 'rm -f "$lock"' EXIT
# Resolve the complete target environment first. A Linux audit host cannot
# install MLX, and checking unexpanded requirements would omit dependencies.
# An image lock is only reduced to the packages of this platform.
# Profiles with a '-' argument also read the separately installed CPU wheel.
uv pip compile "${requirements[@]}" --python-version "$version" --python-platform "$platform" \
  --no-build --no-header --no-annotate --generate-hashes --quiet --output-file "$lock" \
  <<<"paddlepaddle==${PADDLEPADDLE_VERSION:-3.3.0}"
echo "Auditing $profile for $platform (Python $version, $(grep -c '^[[:alnum:]]' "$lock") packages)"
"${PYTHON_BIN:-python}" -m pip_audit --strict --disable-pip --require-hashes ${ignored[@]+"${ignored[@]}"} -r "$lock"
