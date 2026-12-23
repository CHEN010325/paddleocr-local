#!/usr/bin/env bash
# Resolve the complete target environment first. A Linux audit host cannot
# install MLX, and checking unexpanded requirements would omit dependencies.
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
  dev) requirements=(requirements-dev.txt) ;;
  cpu) requirements=(requirements-paddle-serving.txt -) ;;
  mac-paddle) requirements=(requirements-macos.txt -) ;;
  mac-mlx) requirements=(requirements-macos.txt requirements-macos-mlx.txt -) ;;
  mac-ovis) requirements=(requirements-macos-ovisocr2.txt requirements-ovisocr3-render.txt) ;;
  mac-hpd) requirements=(requirements-macos-hpd-parsing.txt) ;;
  mac-unlimited) requirements=(requirements-macos-unlimited-ocr.txt) ;;
  *) echo "Usage: $0 dev|cpu|mac-paddle|mac-mlx|mac-ovis|mac-hpd|mac-unlimited [python-version]" >&2; exit 2 ;;
esac

lock="$(mktemp)"
trap 'rm -f "$lock"' EXIT
# Profiles with a '-' argument also read the separately installed CPU wheel.
uv pip compile "${requirements[@]}" --python-version "$version" --python-platform "$platform" \
  --no-build --no-header --no-annotate --generate-hashes --quiet --output-file "$lock" \
  <<<"paddlepaddle==${PADDLEPADDLE_VERSION:-3.3.0}"
echo "Auditing $profile for $platform (Python $version, $(grep -c '^[[:alnum:]]' "$lock") packages)"
"${PYTHON_BIN:-python}" -m pip_audit --strict --disable-pip --require-hashes -r "$lock"
