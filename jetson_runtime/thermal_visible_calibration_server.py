#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time
from urllib.parse import urlsplit

from nevex_xr.thermal_visible_calibration import (
    DEFAULT_CALIBRATION_MATCH_WINDOW_MS,
    DEFAULT_CALIBRATION_SAMPLE_INTERVAL_MS,
    DEFAULT_CALIBRATION_THERMAL_BASE_URL,
    DEFAULT_CALIBRATION_VISIBLE_EYE,
    ThermalVisibleCalibrationState,
    build_calibration_health_payload,
    build_calibration_meta_payload,
    build_calibration_result_payload,
    build_calibration_status_payload,
    run_calibration_workers,
)


DEFAULT_CALIBRATION_SERVER_PORT = 8094


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Expose a separate thermal-visible calibration service that tracks "
            "hot thermal blobs, visible motion centroids, and a basic scale + "
            "translation transform."
        ),
    )
    parser.add_argument(
        "--thermal-base-url",
        default=DEFAULT_CALIBRATION_THERMAL_BASE_URL,
        help="Base URL for the existing thermal service.",
    )
    parser.add_argument(
        "--visible-eye",
        default=DEFAULT_CALIBRATION_VISIBLE_EYE,
        choices=["left", "right"],
        help="Visible eye to read from the preview shared-memory source.",
    )
    parser.add_argument(
        "--match-window-ms",
        type=float,
        default=DEFAULT_CALIBRATION_MATCH_WINDOW_MS,
        help="Maximum monotonic timestamp delta for matching thermal and visible detections.",
    )
    parser.add_argument(
        "--sample-interval-ms",
        type=int,
        default=DEFAULT_CALIBRATION_SAMPLE_INTERVAL_MS,
        help="Polling interval for both thermal and visible detection workers.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="HTTP bind host for the calibration service.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_CALIBRATION_SERVER_PORT,
        help="HTTP bind port for the calibration service.",
    )
    return parser.parse_args()


def build_handler(
    state: ThermalVisibleCalibrationState,
    *,
    thermal_base_url: str,
):
    class CalibrationRequestHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed_url = urlsplit(self.path)
            snapshot = state.snapshot()
            health_payload = build_calibration_health_payload(snapshot)

            if parsed_url.path == "/healthz":
                self._send_json(health_payload, HTTPStatus.OK, health_payload)
                return

            if parsed_url.path == "/status.json":
                payload = build_calibration_status_payload(snapshot)
                self._send_json(payload, HTTPStatus.OK, health_payload)
                return

            if parsed_url.path == "/result.json":
                payload = build_calibration_result_payload(snapshot)
                self._send_json(payload, HTTPStatus.OK, health_payload)
                return

            if parsed_url.path == "/meta.json":
                payload = build_calibration_meta_payload(
                    snapshot,
                    thermal_base_url=thermal_base_url,
                )
                self._send_json(payload, HTTPStatus.OK, health_payload)
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Unknown endpoint.")

        def _send_json(
            self,
            payload: dict[str, object],
            status: HTTPStatus,
            health_payload: dict[str, object],
        ) -> None:
            encoded_payload = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded_payload)))
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header(
                "X-Calibration-Service-Session-Id",
                str(payload.get("serviceSessionId") or state.service_session_id),
            )
            self.send_header(
                "X-Calibration-Health-State",
                str(health_payload.get("healthState", "unknown")),
            )
            self.send_header(
                "X-Calibration-Visible-Eye",
                state.visible_eye,
            )
            self.end_headers()
            self.wfile.write(encoded_payload)

        def log_message(self, format: str, *args) -> None:  # noqa: A003
            return

    return CalibrationRequestHandler


def main() -> None:
    args = parse_args()
    started_at_ms = int(time.time() * 1000)
    service_session_id = (
        f"thermal-visible-calibration-{started_at_ms}-{time.monotonic_ns()}"
    )
    state = ThermalVisibleCalibrationState(
        service_session_id=service_session_id,
        visible_eye=args.visible_eye,
        match_window_ms=args.match_window_ms,
    )
    stop_event = threading.Event()
    worker_threads = run_calibration_workers(
        state=state,
        stop_event=stop_event,
        thermal_base_url=args.thermal_base_url,
        visible_eye=args.visible_eye,
        sample_interval_ms=args.sample_interval_ms,
    )
    server = ThreadingHTTPServer(
        (args.host, args.port),
        build_handler(state, thermal_base_url=args.thermal_base_url),
    )

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()
        for thread in worker_threads:
            thread.join(timeout=1.0)


if __name__ == "__main__":
    main()
