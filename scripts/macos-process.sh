# shellcheck shell=bash
# Starting, checking and stopping the macOS services. Sourced, never run.
# Each service has run/NAME.pid and logs/NAME.log (and .log.1, the run before).
# Keep this file compatible with the Bash 3.2 that ships with macOS.

LAUNCHER_LOCK="run/macos-launcher.lock"

pid_from_file() {
  local pid
  pid="$(cat "$1" 2>/dev/null || true)"
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
  echo "$pid"
}

is_expected_process() {
  # is_expected_process PID_FILE "PART OF THE COMMAND"
  local pid
  pid="$(pid_from_file "$1")" || return 1
  kill -0 "$pid" >/dev/null 2>&1 || return 1
  ps -ww -p "$pid" -o command= 2>/dev/null | grep -Fq -- "$2"
}

expected_command() {
  # Process IDs are used again by the system, so the command is always compared.
  case "$1" in
    macos-controller) echo "macos_controller:app" ;;
    pandocr-web) echo "server.py" ;;
    paddlex|ppocrv6) echo "paddlex --serve" ;;
    mlx-vlm) echo "mlx_vlm" ;;
    unlimited-ocr) echo "unlimited_ocr_adapter:app" ;;
    ovisocr2) echo "ovisocr2_adapter:app" ;;
    hpd-parsing) echo "hpd_parsing_adapter:app" ;;
    hpd-parsing-backend) echo "hpd_parsing_macos_server:app" ;;
  esac
}

probe() {
  # The header holds a token, so it must not appear among the arguments.
  if [[ -n "${PROBE_HEADER:-}" ]]; then
    curl --noproxy '*' --connect-timeout 2 --max-time 5 -fsS -H @- "$1" <<<"$PROBE_HEADER" >/dev/null 2>&1
  else
    curl --noproxy '*' --connect-timeout 2 --max-time 5 -fsS "$1" >/dev/null 2>&1
  fi
}

wait_for_service() {
  # wait_for_service NAME LABEL URL SECONDS
  local name="$1" label="$2" url="$3" deadline=$((SECONDS + $4)) ready
  while true; do
    ready=0
    if probe "$url"; then ready=1; fi
    # An answer counts only if our own process still runs: another program that
    # took the port in the meantime would answer as well.
    if ! is_expected_process "run/$name.pid" "$(expected_command "$name")"; then
      echo "$label exited before becoming ready. The end of logs/$name.log:"
      break
    fi
    if ((ready)); then return 0; fi
    if ((SECONDS >= deadline)); then
      echo "$label did not become ready within ${4}s. The end of logs/$name.log:"
      break
    fi
    sleep 2
  done
  tail -n 100 "logs/$name.log" || true
  return 1
}

start_service() {
  # start_service NAME LABEL HOST PORT PORT_SETTING HEALTH_PATH COMMAND...
  # A service that runs is kept. Uses LAUNCHER_PYTHON and, if set, SERVICE_TIMEOUT.
  local name="$1" label="$2" host="$3" port="$4" port_setting="$5" health="$6"
  shift 6
  mkdir -p run logs
  if is_expected_process "run/$name.pid" "$(expected_command "$name")"; then
    echo "$label is already running (process $(cat "run/$name.pid"))"
  else
    rm -f "run/$name.pid"
    echo "Starting $label on ${host}:${port}"
    if ! "$LAUNCHER_PYTHON" scripts/macos_services.py launch \
      "logs/$name.log" "$host" "$port" "$port_setting" "$@" > "run/$name.pid"; then
      rm -f "run/$name.pid"
      return 1
    fi
  fi
  wait_for_service "$name" "$label" "$(service_url "$host" "$port" "$health")" \
    "${SERVICE_TIMEOUT:-$STARTUP_TIMEOUT_SECONDS}"
}

stop_service() {
  # stop_service NAME LABEL
  local pid_file="run/$1.pid" label="$2" expected pid second
  expected="$(expected_command "$1")"
  if [[ ! -f "$pid_file" ]]; then return 0; fi
  if ! is_expected_process "$pid_file" "$expected"; then
    pid="$(pid_from_file "$pid_file" || echo unknown)"
    if [[ "$pid" != unknown ]] && kill -0 "$pid" >/dev/null 2>&1; then
      echo "$label: process $pid belongs to another program; leaving it alone."
    fi
    rm -f "$pid_file"
    return 0
  fi
  pid="$(pid_from_file "$pid_file")"
  echo "Stopping $label ($pid)"
  kill "$pid" >/dev/null 2>&1 || true
  for second in {1..25}; do
    if ! is_expected_process "$pid_file" "$expected"; then
      rm -f "$pid_file"
      return 0
    fi
    if ((second == 20)); then
      echo "Force stopping $label ($pid)"
      kill -9 "$pid" >/dev/null 2>&1 || true
    fi
    sleep 1
  done
  echo "$label ($pid) did not stop; refusing to start another model." >&2
  return 1
}

stop_models() {
  local failed=0
  rm -f run/macos-models.state
  stop_service ovisocr2 "OvisOCR3 adapter" || failed=1
  stop_service unlimited-ocr "Unlimited-OCR-2 adapter" || failed=1
  stop_service paddlex "PaddleOCR-VL service" || failed=1
  stop_service ppocrv6 "PP-OCRv6 service" || failed=1
  stop_service mlx-vlm "MLX-VLM service" || failed=1
  stop_service hpd-parsing "HPD-Parsing adapter" || failed=1
  stop_service hpd-parsing-backend "HPD-Parsing backend" || failed=1
  return "$failed"
}

lock_holders() {
  # The launchers that hold the lock and still run.
  local pid
  for pid in $(cat "$LAUNCHER_LOCK/pids" 2>/dev/null || true); do
    if [[ "$pid" =~ ^[1-9][0-9]*$ ]] && kill -0 "$pid" >/dev/null 2>&1 &&
       ps -ww -p "$pid" -o command= 2>/dev/null | grep -Eq 'macos.*\.(sh|command)'; then
      echo "$pid"
    fi
  done
}

acquire_launcher_lock() {
  # One start or stop at a time. A launcher that another one calls shares its lock.
  # With "take over", launchers that are at work are ended.
  local holders attempt
  mkdir -p run
  if [[ -n "${PANDOCR_MACOS_LOCK_OWNER:-}" ]] &&
     [[ "$(head -n 1 "$LAUNCHER_LOCK/pids" 2>/dev/null || true)" == "$PANDOCR_MACOS_LOCK_OWNER" ]]; then
    echo "$$" >> "$LAUNCHER_LOCK/pids"
    return 0
  fi
  for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if mkdir "$LAUNCHER_LOCK" 2>/dev/null; then
      echo "$$" > "$LAUNCHER_LOCK/pids"
      export PANDOCR_MACOS_LOCK_OWNER="$$"
      trap 'rm -rf "$LAUNCHER_LOCK"' EXIT
      return 0
    fi
    holders="$(lock_holders)"
    if [[ -z "$holders" ]]; then
      # Left over from a launcher that was killed, unless it was made just now.
      if ((attempt > 1)); then rm -rf "$LAUNCHER_LOCK"; else sleep 1; fi
    elif [[ "${1:-}" == "take over" ]]; then
      echo "Ending the start that is in progress."
      # shellcheck disable=SC2086
      kill $holders >/dev/null 2>&1 || true
      sleep 1
    else
      echo "The macOS services are being started or stopped already (process ${holders%%$'\n'*})." >&2
      echo "Wait until that is done, or end it with: make mac-down" >&2
      return 1
    fi
  done
  echo "Cannot lock $LAUNCHER_LOCK. Remove that folder if no other launcher runs." >&2
  return 1
}
