#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

ACTION="${1:-ensure}"
READY_TIMEOUT_SECONDS="${NEVEX_XR_READY_TIMEOUT_SECONDS:-30}"
READY_HOST_OVERRIDE="${NEVEX_XR_READY_HOST:-}"
SENDER_PORT="${NEVEX_XR_SENDER_PORT:-8090}"
SENDER_PATH_SUFFIX="${NEVEX_XR_SENDER_PATH_SUFFIX:-/jetson/messages}"
THERMAL_PORT="${NEVEX_P2_PRO_THERMAL_PORT:-8092}"
CALIBRATION_PORT="${NEVEX_THERMAL_VISIBLE_CALIBRATION_PORT:-8094}"

SENDER_ENSURE_SCRIPT="${REPO_ROOT}/samsung_xr_app/scripts/ensure_jetson_sender_runtime.sh"
THERMAL_ENSURE_SCRIPT="${REPO_ROOT}/jetson_runtime/ensure_p2_pro_thermal_server.sh"
CALIBRATION_ENSURE_SCRIPT="${REPO_ROOT}/jetson_runtime/ensure_thermal_visible_calibration_server.sh"

cleanup_performed=()

usage() {
  cat <<'EOF'
Usage:
  ./jetson_runtime/ensure_live_validation_window.sh [ensure|status]

Commands:
  ensure   Safely clean up stale preview owners, ensure 8090/8092/8094, and wait
           until the full live validation window is ready. Default.
  status   Print the current live-window readiness JSON and exit non-zero if the
           full window is not ready.

Environment overrides:
  NEVEX_XR_READY_TIMEOUT_SECONDS
  NEVEX_XR_READY_HOST
  NEVEX_XR_SENDER_PORT
  NEVEX_XR_SENDER_PATH_SUFFIX
  NEVEX_P2_PRO_THERMAL_PORT
  NEVEX_THERMAL_VISIBLE_CALIBRATION_PORT
EOF
}

resolve_ready_host() {
  if [[ -n "${READY_HOST_OVERRIDE}" ]]; then
    printf '%s\n' "${READY_HOST_OVERRIDE}"
    return 0
  fi

  local routed_ip=""
  routed_ip="$(
    ip -4 route get 1.1.1.1 2>/dev/null \
      | awk '{
          for (i = 1; i <= NF; i += 1) {
            if ($i == "src") {
              print $(i + 1)
              exit
            }
          }
        }'
  )"
  if [[ -n "${routed_ip}" ]]; then
    printf '%s\n' "${routed_ip}"
    return 0
  fi

  hostname -I 2>/dev/null \
    | awk '{
        for (i = 1; i <= NF; i += 1) {
          if ($i !~ /^127\./) {
            print $i
            exit
          }
        }
      }'
}

READY_HOST="$(resolve_ready_host)"
if [[ -z "${READY_HOST}" ]]; then
  echo "[ensure-live-window] could not resolve a LAN-facing ready host; set NEVEX_XR_READY_HOST." >&2
  exit 1
fi

listener_pids_for_port() {
  local port="$1"
  ss -ltnp "( sport = :${port} )" 2>/dev/null \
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

listener_exists_for_port() {
  local port="$1"
  listener_pids_for_port "${port}" | awk '
    NF { found = 1 }
    END { exit found ? 0 : 1 }
  '
}

active_connections_for_port() {
  local port="$1"
  ss -tn "( sport = :${port} or dport = :${port} )" 2>/dev/null \
    | awk 'NR > 1 && $1 == "ESTAB" {print}'
}

is_sender_pid() {
  local pid="$1"
  local command_text
  command_text="$(ps -p "${pid}" -o args= 2>/dev/null || true)"
  [[ "${command_text}" == *"jetson_sender_runtime.mjs"* ]] &&
    [[ "${command_text}" == *"--capture-backend jetson"* ]]
}

resolve_sender_pid() {
  local pid=""
  while read -r pid; do
    [[ -z "${pid}" ]] && continue
    if is_sender_pid "${pid}"; then
      printf '%s\n' "${pid}"
      return 0
    fi
  done < <(listener_pids_for_port "${SENDER_PORT}" || true)
  return 1
}

list_conflicting_preview_owners() {
  ps -eo pid=,ppid=,args= 2>/dev/null \
    | awk '
        /app\.py --mode stereo-preview-publisher/ && $0 !~ /awk/ { print }
        /gst-launch-1\.0/ && /nvarguscamerasrc/ && $0 !~ /awk/ { print }
      '
}

wait_for_processes_to_exit() {
  local pid_list="$1"
  local attempt
  for attempt in $(seq 1 10); do
    if [[ -z "${pid_list}" ]]; then
      return 0
    fi
    if ! ps -p ${pid_list} >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}

cleanup_stale_preview_owners() {
  local stale_lines=""
  local stale_pids=""
  local active_connections=""

  stale_lines="$(list_conflicting_preview_owners || true)"
  if [[ -z "${stale_lines}" ]]; then
    return 0
  fi

  active_connections="$(active_connections_for_port "${SENDER_PORT}" || true)"
  if [[ -n "${active_connections}" ]]; then
    echo "[ensure-live-window] refusing stale preview cleanup because active 8090 connections still exist:" >&2
    printf '%s\n' "${active_connections}" >&2
    return 1
  fi

  stale_pids="$(
    printf '%s\n' "${stale_lines}" \
      | awk '{print $1}' \
      | xargs 2>/dev/null || true
  )"
  if [[ -z "${stale_pids}" ]]; then
    return 0
  fi

  echo "[ensure-live-window] cleaning stale preview/Argus owners: ${stale_pids}"
  cleanup_performed+=("${stale_pids}")
  kill ${stale_pids} 2>/dev/null || true
  if wait_for_processes_to_exit "${stale_pids}"; then
    return 0
  fi

  kill -TERM ${stale_pids} 2>/dev/null || true
  if wait_for_processes_to_exit "${stale_pids}"; then
    return 0
  fi

  kill -KILL ${stale_pids} 2>/dev/null || true
  if ! wait_for_processes_to_exit "${stale_pids}"; then
    echo "[ensure-live-window] stale preview/Argus owners did not exit cleanly: ${stale_pids}" >&2
    return 1
  fi
}

lan_websocket_ready() {
  python3 - "${READY_HOST}" "${SENDER_PORT}" "${SENDER_PATH_SUFFIX}" <<'PY'
import base64
import os
import socket
import sys

host = sys.argv[1]
port = int(sys.argv[2])
path = sys.argv[3]
key = base64.b64encode(os.urandom(16)).decode("ascii")
request = (
    f"GET {path} HTTP/1.1\r\n"
    f"Host: {host}:{port}\r\n"
    "Upgrade: websocket\r\n"
    "Connection: Upgrade\r\n"
    f"Sec-WebSocket-Key: {key}\r\n"
    "Sec-WebSocket-Version: 13\r\n"
    "X-Forwarded-For: 127.0.0.1\r\n"
    "\r\n"
).encode("utf-8")

try:
    with socket.create_connection((host, port), timeout=2.0) as sock:
        sock.settimeout(2.0)
        sock.sendall(request)
        response = sock.recv(4096).decode("utf-8", errors="replace")
        first_line = response.splitlines()[0] if response else ""
        if "101 Switching Protocols" not in first_line:
            raise SystemExit(1)
        mask = os.urandom(4)
        sock.sendall(bytes([0x88, 0x80]) + mask)
        try:
            sock.recv(512)
        except Exception:
            pass
except Exception:
    raise SystemExit(1)
PY
}

thermal_ready() {
  "${THERMAL_ENSURE_SCRIPT}" status >/dev/null 2>&1
}

calibration_ready() {
  "${CALIBRATION_ENSURE_SCRIPT}" status >/dev/null 2>&1
}

print_status_json() {
  local sender_pid=""
  local sender_pid_alive="false"
  local listener8090="false"
  local thermal_ok="false"
  local calibration_ok="false"
  local lan_ready="false"
  local stale_lines=""
  local cleanup_json="[]"
  local active_connections=""

  if sender_pid="$(resolve_sender_pid 2>/dev/null || true)"; then
    if [[ -n "${sender_pid}" ]] && kill -0 "${sender_pid}" 2>/dev/null; then
      sender_pid_alive="true"
    fi
  fi
  if listener_exists_for_port "${SENDER_PORT}"; then
    listener8090="true"
  fi
  if thermal_ready; then
    thermal_ok="true"
  fi
  if calibration_ready; then
    calibration_ok="true"
  fi
  if lan_websocket_ready; then
    lan_ready="true"
  fi
  stale_lines="$(list_conflicting_preview_owners || true)"
  active_connections="$(active_connections_for_port "${SENDER_PORT}" || true)"
  if ((${#cleanup_performed[@]} > 0)); then
    cleanup_json="$(
      printf '%s\n' "${cleanup_performed[@]}" \
        | python3 -c 'import json, sys; print(json.dumps([line.strip() for line in sys.stdin if line.strip()]))'
    )"
  fi

  READY_HOST_ENV="${READY_HOST}" \
  SENDER_PID_ENV="${sender_pid}" \
  SENDER_PID_ALIVE_ENV="${sender_pid_alive}" \
  LISTENER8090_ENV="${listener8090}" \
  THERMAL_OK_ENV="${thermal_ok}" \
  CALIBRATION_OK_ENV="${calibration_ok}" \
  LAN_READY_ENV="${lan_ready}" \
  STALE_LINES_ENV="${stale_lines}" \
  ACTIVE_CONNECTIONS_ENV="${active_connections}" \
  CLEANUP_JSON_ENV="${cleanup_json}" \
  python3 - <<'PY'
import json
import os

sender_pid_text = os.environ.get("SENDER_PID_ENV", "").strip()
sender_pid = int(sender_pid_text) if sender_pid_text else None
stale_lines = os.environ.get("STALE_LINES_ENV", "").strip()
active_connections = os.environ.get("ACTIVE_CONNECTIONS_ENV", "").strip()
cleanup_json = os.environ.get("CLEANUP_JSON_ENV", "[]")

payload = {
    "ok": all([
        os.environ.get("SENDER_PID_ALIVE_ENV") == "true",
        os.environ.get("LISTENER8090_ENV") == "true",
        os.environ.get("THERMAL_OK_ENV") == "true",
        os.environ.get("CALIBRATION_OK_ENV") == "true",
        os.environ.get("LAN_READY_ENV") == "true",
        not stale_lines,
    ]),
    "readyHost": os.environ.get("READY_HOST_ENV"),
    "senderPid": sender_pid,
    "senderPidAlive": os.environ.get("SENDER_PID_ALIVE_ENV") == "true",
    "listener8090": os.environ.get("LISTENER8090_ENV") == "true",
    "thermalOk": os.environ.get("THERMAL_OK_ENV") == "true",
    "calibrationOk": os.environ.get("CALIBRATION_OK_ENV") == "true",
    "lanReady": os.environ.get("LAN_READY_ENV") == "true",
    "stalePreviewOwners": stale_lines.splitlines() if stale_lines else [],
    "activeConnections": active_connections.splitlines() if active_connections else [],
    "cleanupPerformed": json.loads(cleanup_json),
}
print(json.dumps(payload, indent=2))
PY
}

wait_for_ready_window() {
  local attempt
  local max_attempts=$((READY_TIMEOUT_SECONDS * 2))
  if (( max_attempts < 1 )); then
    max_attempts=1
  fi

  for attempt in $(seq 1 "${max_attempts}"); do
    if resolve_sender_pid >/dev/null 2>&1 \
      && listener_exists_for_port "${SENDER_PORT}" \
      && thermal_ready \
      && calibration_ready \
      && lan_websocket_ready \
      && [[ -z "$(list_conflicting_preview_owners || true)" ]]; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

ensure_window_ready() {
  cleanup_stale_preview_owners
  "${THERMAL_ENSURE_SCRIPT}" ensure
  "${CALIBRATION_ENSURE_SCRIPT}" ensure
  bash "${SENDER_ENSURE_SCRIPT}"

  if ! wait_for_ready_window; then
    echo "[ensure-live-window] full live validation window did not become ready within ${READY_TIMEOUT_SECONDS}s." >&2
    print_status_json
    return 1
  fi

  print_status_json
}

case "${ACTION}" in
  ensure|start)
    ensure_window_ready
    ;;
  status)
    if print_status_json; then
      :
    fi
    if ! resolve_sender_pid >/dev/null 2>&1 || ! listener_exists_for_port "${SENDER_PORT}" || ! thermal_ready || ! calibration_ready || ! lan_websocket_ready || [[ -n "$(list_conflicting_preview_owners || true)" ]]; then
      exit 1
    fi
    ;;
  help|-h|--help)
    usage
    ;;
  *)
    usage >&2
    exit 1
    ;;
esac
