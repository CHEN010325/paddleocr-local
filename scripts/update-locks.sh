#!/usr/bin/env bash
# Write the exact versions and hashes that the CPU images install.
#   scripts/update-locks.sh            after a change of a requirements file
#   scripts/update-locks.sh --upgrade  take new versions of indirect dependencies
#   scripts/update-locks.sh --check    fail if a lock does not fit its requirements
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

mode="${1:-}"
stale=()

versions() { sed -n "s/^\([[:alnum:]][^\\]*[^ \\]\).*/\1/p" "$1" | tr -d '\r'; }

lock() {
  # lock NAME REQUIREMENTS [uv options]
  local target="requirements-$1.lock" result
  shift
  result="$(mktemp)"
  # uv keeps the versions of an existing output file when they still fit.
  if [[ "$mode" != --upgrade && -f "$target" ]]; then cat "$target" >"$result"; fi
  uv pip compile "$@" --universal --python-version 3.12 --no-build --generate-hashes \
    --no-annotate --quiet --output-file "$result" \
    --custom-compile-command "bash scripts/update-locks.sh"
  if [[ "$mode" == --check ]]; then
    # Versions only: a project may add files, and so hashes, to a version later.
    cmp -s <(versions "$target") <(versions "$result") || stale+=("$target")
    rm -f "$result"
  else
    cat "$result" >"$target"
    rm -f "$result"
    echo "$target: $(grep -c '^[[:alnum:]]' "$target") packages"
  fi
}

lock web requirements.txt
lock office requirements-office.txt
lock hpd-adapter requirements-hpd-adapter.txt
# Dockerfile.cpu installs Paddle itself from the package index of Paddle, without
# the old versions of other packages in that index.
lock cpu requirements-paddle-serving.txt - --no-emit-package paddlepaddle \
  <<<"paddlepaddle==$(sed -n 's/.*paddlepaddle==\([0-9.]*\).*/\1/p' Dockerfile.cpu)"

if ((${#stale[@]})); then
  echo "Out of date: ${stale[*]}. Run bash scripts/update-locks.sh" >&2
  exit 1
fi
