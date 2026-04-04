#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

HOST="${NEVEX_THERMAL_VISIBLE_CALIBRATION_HOST:-0.0.0.0}"
PORT="${NEVEX_THERMAL_VISIBLE_CALIBRATION_PORT:-8094}"
THERMAL_BASE_URL="${NEVEX_THERMAL_VISIBLE_CALIBRATION_THERMAL_BASE_URL:-http://127.0.0.1:8092}"
VISIBLE_EYE="${NEVEX_THERMAL_VISIBLE_CALIBRATION_VISIBLE_EYE:-left}"
MATCH_WINDOW_MS="${NEVEX_THERMAL_VISIBLE_CALIBRATION_MATCH_WINDOW_MS:-150}"
SAMPLE_INTERVAL_MS="${NEVEX_THERMAL_VISIBLE_CALIBRATION_SAMPLE_INTERVAL_MS:-100}"
FORCE_RESTART="${NEVEX_THERMAL_VISIBLE_CALIBRATION_FORCE_RESTART:-0}"
LOG_FILE="${NEVEX_THERMAL_VISIBLE_CALIBRATION_LOG_FILE:-/tmp/nevex_thermal_visible_calibration_${PORT}.log}"
HEALTH_HOST="${NEVEX_THERMAL_VISIBLE_CALIBRATION_HEALTH_HOST:-127.0.0.1}"
ACTION="${1:-ensure}"

existing_pids=()
expected_pids=()
unexpected_pids=()

usage() {
  cat <<'EOF'
Usage:
  ./jetson_runtime/ensure_thermal_visible_calibration_server.sh [ensure|start|stop|restart|status]

Commands:
  ensure   Start the calibration service if it is not already healthy. Default.
  start    Alias for ensure.
  stop     Stop the managed calibration service on the configured port.
  restart  Restart the managed calibration service on the configured port.
  status   Print the current calibration status payload.

Environment overrides:
  NEVEX_THERMAL_VISIBLE_CALIBRATION_HOST
  NEVEX_THERMAL_VISIBLE_CALIBRATION_PORT
  NEVEX_THERMAL_VISIBLE_CALIBRATION_THERMAL_BASE_URL
  NEVEX_THERMAL_VISIBLE_CALIBRATION_VISIBLE_EYE
  NEVEX_THERMAL_VISIBLE_CALIBRATION_MATCH_WINDOW_MS
  NEVEX_THERMAL_VISIBLE_CALIBRATION_SAMPLE_INTERVAL_MS
  NEVEX_THERMAL_VISIBLE_CALIBRATION_LOG_FILE
  NEVEX_THERMAL_VISIBLE_CALIBRATION_HEALTH_HOST
  NEVEX_THERMAL_VISIBLE_CALIBRATION_FORCE_RESTART
EOF
}

listener_pids_for_port() {
  ss -ltnp "( sport = :${PORT} )" \
    | awk '
        NR > 1 {
          line = $0
          while (match(line, /pid=[0-9]+/)) {
            pid = substr(line, RSTART + 4, RLENGTH - 4)
            print pid
            line = substr(line, RSTART + RLENGTH)
          }
        }
      ' \
    | sort -u
}

is_expected_server_pid() {
  local pid="$1"
  ps -p "$pid" -o cmd= | awk '
    /thermal_visible_calibration_server\.py/ { found = 1 }
    END { exit found ? 0 : 1 }
  '
}

resolve_listener_sets() {
  mapfile -t existing_pids < <(listener_pids_for_port || true)
  expected_pids=()
  unexpected_pids=()

  for pid in "${existing_pids[@]}"; do
    if is_expected_server_pid "$pid"; then
      expected_pids+=("$pid")
    else
      unexpected_pids+=("$pid")
    fi
  done
}

fetch_endpoint_json() {
  local endpoint_path="$1"
  python3 - "$HEALTH_HOST" "$PORT" "$endpoint_path" <<'PY'
import sys
import urllib.request

host = sys.argv[1]
port = sys.argv[2]
endpoint_path = sys.argv[3]
url = f"http://{host}:{port}{endpoint_path}"

with urllib.request.urlopen(url, timeout=2.0) as response:
    if response.status != 200:
        raise SystemExit(1)
    print(response.read().decode("utf-8"))
PY
}

health_endpoint_ready() {
  python3 - "$HEALTH_HOST" "$PORT" <<'PY'
import json
import sys
import urllib.request

host = sys.argv[1]
port = sys.argv[2]
url = f"http://{host}:{port}/healthz"

try:
    with urllib.request.urlopen(url, timeout=2.0) as response:
        if response.status != 200:
            raise SystemExit(1)
        payload = json.loads(response.read().decode("utf-8"))
        state = payload.get("healthState")
        if state not in {
            "error",
            "ready",
            "tracking",
            "collecting_matches",
            "waiting_for_visible_source",
            "waiting_for_thermal_source",
        }:
            raise SystemExit(1)
except Exception:
    raise SystemExit(1)
PY
}

port_has_listener() {
  listener_pids_for_port | awk '
    NF { found = 1 }
    END { exit found ? 0 : 1 }
  '
}

wait_for_port_release() {
  local attempt
  for attempt in $(seq 1 10); do
    if port_has_listener; then
      sleep 1
      continue
    fi
    return 0
  done
  return 1
}

wait_for_startup() {
  local pid="$1"
  local attempt
  for attempt in $(seq 1 15); do
    if ! kill -0 "$pid" 2>/dev/null; then
      return 1
    fi
    if health_endpoint_ready; then
      return 0
    fi
    sleep 1
  done
  return 1
}

stop_expected_server() {
  if ((${#expected_pids[@]} == 0)); then
    return 0
  fi
  kill "${expected_pids[@]}"
  if ! wait_for_port_release; then
    echo "[ensure-thermal-visible-calibration] calibration port ${PORT} did not release" >&2
    exit 1
  fi
}

assert_expected_port_owner() {
  if ((${#unexpected_pids[@]} > 0)); then
    echo "[ensure-thermal-visible-calibration] refusing to manage port ${PORT}; unexpected listener pid(s): ${unexpected_pids[*]}" >&2
    exit 1
  fi
}

start_or_ensure_server() {
  resolve_listener_sets
  assert_expected_port_owner

  if ((${#expected_pids[@]} > 0)) && [[ "$FORCE_RESTART" != "1" ]]; then
    if health_endpoint_ready; then
      echo "[ensure-thermal-visible-calibration] calibration server already reachable on ${HOST}:${PORT} (pid(s): ${expected_pids[*]})"
      return 0
    fi
    echo "[ensure-thermal-visible-calibration] listener exists but health endpoint is not ready; restarting pid(s): ${expected_pids[*]}"
    FORCE_RESTART=1
  fi

  if ((${#expected_pids[@]} > 0)) && [[ "$FORCE_RESTART" == "1" ]]; then
    echo "[ensure-thermal-visible-calibration] restarting calibration server pid(s): ${expected_pids[*]}"
    stop_expected_server
  fi

  echo "[ensure-thermal-visible-calibration] starting calibration server on ${HOST}:${PORT}"
  echo "[ensure-thermal-visible-calibration] log file: ${LOG_FILE}"
  nohup python3 "${REPO_ROOT}/jetson_runtime/thermal_visible_calibration_server.py" \
    --host "${HOST}" \
    --port "${PORT}" \
    --thermal-base-url "${THERMAL_BASE_URL}" \
    --visible-eye "${VISIBLE_EYE}" \
    --match-window-ms "${MATCH_WINDOW_MS}" \
    --sample-interval-ms "${SAMPLE_INTERVAL_MS}" \
    >"${LOG_FILE}" 2>&1 < /dev/null &
  local server_pid="$!"

  if ! wait_for_startup "$server_pid"; then
    echo "[ensure-thermal-visible-calibration] calibration server failed to become reachable; inspect ${LOG_FILE}" >&2
    exit 1
  fi

  echo "[ensure-thermal-visible-calibration] calibration server ready (pid ${server_pid})"
}

stop_server() {
  resolve_listener_sets
  assert_expected_port_owner

  if ((${#expected_pids[@]} == 0)); then
    echo "[ensure-thermal-visible-calibration] calibration server is already stopped on port ${PORT}"
    return 0
  fi

  echo "[ensure-thermal-visible-calibration] stopping calibration server pid(s): ${expected_pids[*]}"
  stop_expected_server
  echo "[ensure-thermal-visible-calibration] calibration server stopped on port ${PORT}"
}

status_server() {
  resolve_listener_sets

  if ! health_endpoint_ready; then
    echo "[ensure-thermal-visible-calibration] calibration server is not reachable on ${HEALTH_HOST}:${PORT}" >&2
    return 1
  fi

  fetch_endpoint_json "/status.json"
}

case "$ACTION" in
  ensure|start)
    start_or_ensure_server
    ;;
  restart)
    FORCE_RESTART=1
    start_or_ensure_server
    ;;
  stop)
    stop_server
    ;;
  status)
    status_server
    ;;
  help|-h|--help)
    usage
    ;;
  *)
    usage >&2
    exit 1
    ;;
esac
