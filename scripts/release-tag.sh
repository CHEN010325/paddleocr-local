#!/usr/bin/env bash
# Check the tag of a release and print what kind of release it is.
# Usage: scripts/release-tag.sh v1.2.3
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

tag="${1:-}"
fail() { echo "$*" >&2; exit 1; }

[[ "$tag" =~ ^v([0-9]+\.[0-9]+\.[0-9]+)(-[0-9A-Za-z.-]+)?$ ]] || fail "$tag is not a version such as v1.2.3 or v1.2.3-rc.1"
version="${BASH_REMATCH[1]}"
suffix="${BASH_REMATCH[2]}"

declared="$(sed -n 's/^PANDOCR_APP_VERSION=\([^[:space:]]*\).*/\1/p' env.txt)"
[[ "${declared%%-*}" == "$version" ]] || fail "$tag does not fit PANDOCR_APP_VERSION=$declared in env.txt"
git merge-base --is-ancestor "$tag^{commit}" origin/main || fail "$tag is not on the main branch"

if [[ -n "$suffix" ]]; then
  printf 'prerelease=true\nlatest=false\n'
else
  # A correction of an older version must not replace a newer one.
  newest="$(git tag --list 'v*' | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -n 1)"
  printf 'prerelease=false\nlatest=%s\n' "$([[ "$newest" == "$tag" ]] && echo true || echo false)"
fi
