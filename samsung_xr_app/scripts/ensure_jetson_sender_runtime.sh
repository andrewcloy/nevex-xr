#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PORT="${NEVEX_XR_SENDER_PORT:-8090}"
HOST="${NEVEX_XR_SENDER_HOST:-0.0.0.0}"
PATH_SUFFIX="${NEVEX_XR_SENDER_PATH_SUFFIX:-/jetson/messages}"
PROFILE="${NEVEX_XR_SENDER_PROFILE:-headset_preview_720p60}"
FPS="${NEVEX_XR_SENDER_FPS:-60}"
HEALTH_LOG_INTERVAL_MS="${NEVEX_XR_SENDER_HEALTH_LOG_INTERVAL_MS:-3000}"
LOG_FILE="${NEVEX_XR_SENDER_LOG_FILE:-/tmp/nevex_jetson_sender_runtime_${PORT}.log}"
PID_FILE="${NEVEX_XR_SENDER_PID_FILE:-/tmp/nevex_jetson_sender_runtime_${PORT}.pid}"
FORCE_RESTART="${NEVEX_XR_SENDER_FORCE_RESTART:-0}"

listener_pids_for_port() {
  ss -ltnp "( sport = :${PORT} )" 2>/dev/null \
    | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' \
    | sort -u
}

active_connections_for_port() {
  ss -tn "( sport = :${PORT} or dport = :${PORT} )" 2>/dev/null \
    | awk 'NR > 1 && $1 == "ESTAB" {print}'
}

is_expected_sender_pid() {
  local pid="$1"
  local command
  command="$(ps -p "${pid}" -o args= 2>/dev/null || true)"
  [[ "${command}" == *"jetson_sender_runtime.mjs"* ]] &&
    [[ "${command}" == *"--capture-backend jetson"* ]]
}

cleanup_orphan_preview_publishers() {
  local preview_pids=""
  local preview_children=""
  preview_pids="$(
    ps -eo pid=,cmd= 2>/dev/null \
      | awk '/app\.py --mode stereo-preview-publisher/ && $0 !~ /awk/ {print $1}'
  )"

  if [[ -z "${preview_pids}" ]]; then
    return 0
  fi

  while read -r preview_pid; do
    [[ -z "${preview_pid}" ]] && continue
    preview_children+=" $(ps -o pid= --ppid "${preview_pid}" 2>/dev/null | xargs)"
  done <<< "${preview_pids}"

  local pids_to_kill=""
  pids_to_kill="$(printf "%s %s" "${preview_children}" "${preview_pids}" | xargs || true)"
  if [[ -z "${pids_to_kill}" ]]; then
    return 0
  fi

  echo "[ensure-jetson-sender] cleaning orphaned preview publisher processes: ${pids_to_kill}"
  kill ${pids_to_kill} 2>/dev/null || true
  sleep 1
}

existing_pids="$(listener_pids_for_port || true)"
if [[ -n "${existing_pids}" ]]; then
  expected_sender_pids=""
  while read -r pid; do
    [[ -z "${pid}" ]] && continue
    if is_expected_sender_pid "${pid}"; then
      expected_sender_pids+="${pid}"$'\n'
    fi
  done <<< "${existing_pids}"

  if [[ -n "${expected_sender_pids}" ]]; then
    if [[ "${FORCE_RESTART}" != "1" ]]; then
      first_expected_pid="$(printf "%s" "${expected_sender_pids}" | awk 'NF {print; exit}')"
      echo "[ensure-jetson-sender] sender already listening on ws://${HOST}:${PORT}${PATH_SUFFIX} (pid=${first_expected_pid})"
      exit 0
    fi

    active_connections="$(active_connections_for_port || true)"
    if [[ -n "${active_connections}" ]]; then
      echo "[ensure-jetson-sender] refusing forced restart because active port ${PORT} connections still exist:" >&2
      printf "%s\n" "${active_connections}" >&2
      exit 1
    fi

    echo "[ensure-jetson-sender] force-restarting idle sender on port ${PORT}"
    while read -r pid; do
      [[ -z "${pid}" ]] && continue
      kill "${pid}" 2>/dev/null || true
    done <<< "${expected_sender_pids}"
    sleep 1
    existing_pids="$(listener_pids_for_port || true)"
    if [[ -n "${existing_pids}" ]]; then
      echo "[ensure-jetson-sender] sender listener on port ${PORT} did not exit cleanly; aborting restart." >&2
      exit 1
    fi
  else
    echo "[ensure-jetson-sender] port ${PORT} is already in use by a different process; refusing to restart." >&2
    exit 1
  fi
fi

cleanup_orphan_preview_publishers

cd "${APP_ROOT}"
echo "[ensure-jetson-sender] starting sender on ws://${HOST}:${PORT}${PATH_SUFFIX} (profile=${PROFILE}, fps=${FPS})"
nohup node ./scripts/jetson_sender_runtime.mjs \
  --provider camera \
  --capture-backend jetson \
  --jetson-preview-enabled true \
  --jetson-profile "${PROFILE}" \
  --fps "${FPS}" \
  --image-mode binary_frame \
  --health-log \
  --health-log-interval-ms "${HEALTH_LOG_INTERVAL_MS}" \
  > "${LOG_FILE}" 2>&1 < /dev/null &
sender_pid="$!"
echo "${sender_pid}" > "${PID_FILE}"

sleep 2
if ! kill -0 "${sender_pid}" 2>/dev/null; then
  echo "[ensure-jetson-sender] sender exited before becoming healthy. Recent log output:" >&2
  if [[ -f "${LOG_FILE}" ]]; then
    tail -n 40 "${LOG_FILE}" >&2
  fi
  exit 1
fi

healthy_pids="$(listener_pids_for_port || true)"
if [[ -z "${healthy_pids}" ]]; then
  echo "[ensure-jetson-sender] sender process started (pid=${sender_pid}) but port ${PORT} is still closed. Recent log output:" >&2
  if [[ -f "${LOG_FILE}" ]]; then
    tail -n 40 "${LOG_FILE}" >&2
  fi
  exit 1
fi

echo "[ensure-jetson-sender] sender listening on ws://${HOST}:${PORT}${PATH_SUFFIX} (pid=${sender_pid}, log=${LOG_FILE})"
