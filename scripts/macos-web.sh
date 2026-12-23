#!/usr/bin/env bash
# Sourced by the macOS launchers. Model environments intentionally do not
# install the Web server's export and controller dependencies.

prepare_macos_web() {
  local bootstrap="$1"
  local venv="${PANDOCR_WEB_MACOS_VENV:-.venv-web-macos}"
  local dependencies="$venv/.installed-requirements.txt"
  if [[ -z "${PANDOCR_WEB_PYTHON:-}" ]]; then
    PANDOCR_WEB_PYTHON="$venv/bin/python"
    if [[ ! -x "$PANDOCR_WEB_PYTHON" ]]; then
      "$bootstrap" -m venv "$venv"
    fi
    if [[ "${PANDOCR_ONE_CLICK_FORCE_SETUP:-0}" == 1 ]] ||
       ! cmp -s requirements.txt "$dependencies" ||
       ! "$PANDOCR_WEB_PYTHON" -c 'import server, exporters, uvicorn' >/dev/null 2>&1; then
      echo "Installing macOS Web and controller dependencies in $venv"
      "$PANDOCR_WEB_PYTHON" -m pip install -r requirements.txt
      "$PANDOCR_WEB_PYTHON" -m pip check
      cp requirements.txt "$dependencies"
    fi
  fi
  "$PANDOCR_WEB_PYTHON" -c 'import server, exporters, uvicorn'
  export PANDOCR_WEB_PYTHON
}
