#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

HOST="${NEVEX_P2_PRO_THERMAL_HOST:-0.0.0.0}"
PORT="${NEVEX_P2_PRO_THERMAL_PORT:-8092}"
DEVICE_PATH="${NEVEX_P2_PRO_DEVICE_PATH:-/dev/video2}"
CAPTURE_WIDTH="${NEVEX_P2_PRO_CAPTURE_WIDTH:-256}"
CAPTURE_HEIGHT="${NEVEX_P2_PRO_CAPTURE_HEIGHT:-384}"
FPS="${NEVEX_P2_PRO_FPS:-25}"
FORCE_RESTART="${NEVEX_P2_PRO_THERMAL_FORCE_RESTART:-0}"
LOG_FILE="${NEVEX_P2_PRO_THERMAL_LOG_FILE:-/tmp/nevex_p2_pro_thermal_server_${PORT}.log}"
HEALTH_HOST="${NEVEX_P2_PRO_THERMAL_HEALTH_HOST:-127.0.0.1}"
ACTION="${1:-ensure}"

existing_pids=()
expected_pids=()
unexpected_pids=()

usage() {
  cat <<'EOF'
Usage:
  ./jetson_runtime/ensure_p2_pro_thermal_server.sh [ensure|start|stop|restart|status]

Commands:
  ensure   Start the thermal service if it is not already healthy. Default.
  start    Alias for ensure.
  stop     Stop the managed thermal service on the configured port.
  restart  Restart the managed thermal service on the configured port.
  status   Print a lightweight status summary for the thermal service.

Environment overrides:
  NEVEX_P2_PRO_THERMAL_HOST
  NEVEX_P2_PRO_THERMAL_PORT
  NEVEX_P2_PRO_DEVICE_PATH
  NEVEX_P2_PRO_CAPTURE_WIDTH
  NEVEX_P2_PRO_CAPTURE_HEIGHT
  NEVEX_P2_PRO_FPS
  NEVEX_P2_PRO_THERMAL_LOG_FILE
  NEVEX_P2_PRO_THERMAL_HEALTH_HOST
  NEVEX_P2_PRO_THERMAL_FORCE_RESTART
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
    /p2_pro_thermal_server\.py/ { found = 1 }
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
        state = payload.get("health", {}).get("state")
        if state not in {"connected", "streaming", "stale", "error"}:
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

status_endpoint_ready() {
  fetch_endpoint_json "/status.json" >/dev/null 2>&1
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
    echo "[ensure-p2-pro-thermal] thermal port ${PORT} did not release after restart request" >&2
    exit 1
  fi
}

assert_expected_port_owner() {
  if ((${#unexpected_pids[@]} > 0)); then
    echo "[ensure-p2-pro-thermal] refusing to manage port ${PORT}; unexpected listener pid(s): ${unexpected_pids[*]}" >&2
    exit 1
  fi
}

start_or_ensure_server() {
  resolve_listener_sets
  assert_expected_port_owner

  if ((${#expected_pids[@]} > 0)) && [[ "$FORCE_RESTART" != "1" ]]; then
    if health_endpoint_ready; then
      echo "[ensure-p2-pro-thermal] thermal server already reachable on ${HOST}:${PORT} (pid(s): ${expected_pids[*]})"
      return 0
    fi
    echo "[ensure-p2-pro-thermal] listener exists but health endpoint is not ready; restarting pid(s): ${expected_pids[*]}"
    FORCE_RESTART=1
  fi

  if ((${#expected_pids[@]} > 0)) && [[ "$FORCE_RESTART" == "1" ]]; then
    echo "[ensure-p2-pro-thermal] restarting thermal server pid(s): ${expected_pids[*]}"
    stop_expected_server
  fi

  echo "[ensure-p2-pro-thermal] starting thermal server on ${HOST}:${PORT}"
  echo "[ensure-p2-pro-thermal] log file: ${LOG_FILE}"
  nohup python3 "${REPO_ROOT}/jetson_runtime/p2_pro_thermal_server.py" \
    --host "${HOST}" \
    --port "${PORT}" \
    --device-path "${DEVICE_PATH}" \
    --capture-width "${CAPTURE_WIDTH}" \
    --capture-height "${CAPTURE_HEIGHT}" \
    --fps "${FPS}" \
    >"${LOG_FILE}" 2>&1 < /dev/null &
  local server_pid="$!"

  if ! wait_for_startup "$server_pid"; then
    echo "[ensure-p2-pro-thermal] thermal server failed to become reachable; inspect ${LOG_FILE}" >&2
    exit 1
  fi

  echo "[ensure-p2-pro-thermal] thermal server ready (pid ${server_pid})"
}

stop_server() {
  resolve_listener_sets
  assert_expected_port_owner

  if ((${#expected_pids[@]} == 0)); then
    echo "[ensure-p2-pro-thermal] thermal server is already stopped on port ${PORT}"
    return 0
  fi

  echo "[ensure-p2-pro-thermal] stopping thermal server pid(s): ${expected_pids[*]}"
  stop_expected_server
  echo "[ensure-p2-pro-thermal] thermal server stopped on port ${PORT}"
}

status_server() {
  resolve_listener_sets

  if status_endpoint_ready; then
    fetch_endpoint_json "/status.json"
    return 0
  fi

  if health_endpoint_ready; then
    HEALTH_PAYLOAD="$(fetch_endpoint_json "/healthz")" \
    EXPECTED_PIDS="${expected_pids[*]-}" \
    UNEXPECTED_PIDS="${unexpected_pids[*]-}" \
    PORT="$PORT" \
    LOG_FILE="$LOG_FILE" \
    python3 - <<'PY'
import json
import os

def split_pids(name: str) -> list[int]:
    value = os.environ.get(name, "").strip()
    if not value:
        return []
    return [int(part) for part in value.split()]

health_payload = json.loads(os.environ["HEALTH_PAYLOAD"])
health = health_payload.get("health", {})

payload = {
    "ok": bool(health_payload.get("ok")),
    "serviceReachable": True,
    "port": int(os.environ["PORT"]),
    "logFile": os.environ["LOG_FILE"],
    "expectedListenerPids": split_pids("EXPECTED_PIDS"),
    "unexpectedListenerPids": split_pids("UNEXPECTED_PIDS"),
    "running": True,
    "healthState": health.get("state"),
    "frameLayout": health_payload.get("frameLayout"),
    "health": health,
}
print(json.dumps(payload, indent=2, sort_keys=True))
PY
    return 0
  fi

  EXPECTED_PIDS="${expected_pids[*]-}" \
  UNEXPECTED_PIDS="${unexpected_pids[*]-}" \
  PORT="$PORT" \
  LOG_FILE="$LOG_FILE" \
  HEALTH_HOST="$HEALTH_HOST" \
  python3 - <<'PY'
import json
import os

def split_pids(name: str) -> list[int]:
    value = os.environ.get(name, "").strip()
    if not value:
        return []
    return [int(part) for part in value.split()]

expected_pids = split_pids("EXPECTED_PIDS")
unexpected_pids = split_pids("UNEXPECTED_PIDS")

payload = {
    "ok": False,
    "serviceReachable": False,
    "port": int(os.environ["PORT"]),
    "healthHost": os.environ["HEALTH_HOST"],
    "logFile": os.environ["LOG_FILE"],
    "expectedListenerPids": expected_pids,
    "unexpectedListenerPids": unexpected_pids,
    "running": bool(expected_pids),
    "healthState": "unreachable",
}
print(json.dumps(payload, indent=2, sort_keys=True))
PY
}

case "$ACTION" in
  ensure|start)
    start_or_ensure_server
    ;;
  stop)
    stop_server
    ;;
  restart)
    FORCE_RESTART=1
    start_or_ensure_server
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
