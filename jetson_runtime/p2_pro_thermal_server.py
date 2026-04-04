#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from nevex_xr.p2_pro_thermal import (
    DEFAULT_P2_PRO_CAPTURE_HEIGHT,
    DEFAULT_P2_PRO_CAPTURE_WIDTH,
    DEFAULT_P2_PRO_DEVICE_PATH,
    DEFAULT_P2_PRO_FPS,
    P2ProThermalCamera,
    P2ProThermalFrame,
    encode_jpeg_bytes,
    encode_png_bytes,
    render_thermal_display_frame,
)

MJPEG_BOUNDARY = "nevex-thermal-frame"
MIN_STALE_AFTER_MS = 250.0
STALE_AFTER_FRAME_MULTIPLIER = 8.0
CAPTURE_RETRY_DELAY_SECONDS = 0.5


class ThermalFrameStore:
    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.latest_frame: P2ProThermalFrame | None = None
        self.camera_runtime_state: dict[str, Any] = {}
        self.last_error: str | None = None
        self.last_frame_at_ms: int | None = None
        self.last_error_at_ms: int | None = None
        self.updated_at_ms: int | None = None
        self.capture_error_count = 0
        self.consecutive_error_count = 0
        self.active_stream_clients = 0
        self.service_started_at_ms = int(time.time() * 1000)
        self.service_started_monotonic_ns = time.monotonic_ns()
        self.service_session_id = (
            f"p2-pro-thermal-{self.service_started_at_ms}-{self.service_started_monotonic_ns}"
        )

    def update_frame(
        self,
        frame: P2ProThermalFrame,
        *,
        camera_runtime_state: dict[str, Any],
    ) -> None:
        with self.condition:
            self.latest_frame = frame
            self.camera_runtime_state = dict(camera_runtime_state)
            self.last_error = None
            now_ms = int(time.time() * 1000)
            self.last_frame_at_ms = now_ms
            self.updated_at_ms = now_ms
            self.consecutive_error_count = 0
            self.condition.notify_all()

    def update_error(
        self,
        message: str,
        *,
        camera_runtime_state: dict[str, Any],
    ) -> None:
        with self.condition:
            self.last_error = message
            self.camera_runtime_state = dict(camera_runtime_state)
            now_ms = int(time.time() * 1000)
            self.last_error_at_ms = now_ms
            self.updated_at_ms = now_ms
            self.capture_error_count += 1
            self.consecutive_error_count += 1
            self.condition.notify_all()

    def snapshot(
        self,
    ) -> tuple[P2ProThermalFrame | None, dict[str, Any]]:
        with self.condition:
            return (
                self.latest_frame,
                {
                    "cameraRuntimeState": dict(self.camera_runtime_state),
                    "lastError": self.last_error,
                    "lastFrameAtMs": self.last_frame_at_ms,
                    "lastErrorAtMs": self.last_error_at_ms,
                    "updatedAtMs": self.updated_at_ms,
                    "captureErrorCount": self.capture_error_count,
                    "consecutiveErrorCount": self.consecutive_error_count,
                    "activeStreamClients": self.active_stream_clients,
                    "serviceStartedAtMs": self.service_started_at_ms,
                    "serviceStartedMonotonicNs": self.service_started_monotonic_ns,
                    "serviceSessionId": self.service_session_id,
                },
            )

    def wait_for_next_frame(
        self,
        *,
        last_frame_index: int | None,
        timeout_seconds: float,
    ) -> tuple[P2ProThermalFrame | None, dict[str, Any]]:
        with self.condition:
            def has_new_frame() -> bool:
                return (
                    self.latest_frame is not None
                    and self.latest_frame.metadata.frame_index != last_frame_index
                )

            if not has_new_frame():
                self.condition.wait(timeout_seconds)
            return (
                self.latest_frame,
                {
                    "cameraRuntimeState": dict(self.camera_runtime_state),
                    "lastError": self.last_error,
                    "lastFrameAtMs": self.last_frame_at_ms,
                    "lastErrorAtMs": self.last_error_at_ms,
                    "updatedAtMs": self.updated_at_ms,
                    "captureErrorCount": self.capture_error_count,
                    "consecutiveErrorCount": self.consecutive_error_count,
                    "activeStreamClients": self.active_stream_clients,
                    "serviceStartedAtMs": self.service_started_at_ms,
                    "serviceStartedMonotonicNs": self.service_started_monotonic_ns,
                    "serviceSessionId": self.service_session_id,
                },
            )

    def increment_stream_clients(self) -> None:
        with self.condition:
            self.active_stream_clients += 1

    def decrement_stream_clients(self) -> None:
        with self.condition:
            self.active_stream_clients = max(0, self.active_stream_clients - 1)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Expose a separate Jetson-side test endpoint for the InfiRay P2 Pro thermal camera.",
    )
    parser.add_argument(
        "--device-path",
        default=DEFAULT_P2_PRO_DEVICE_PATH,
        help="Thermal V4L2 device path.",
    )
    parser.add_argument(
        "--capture-width",
        type=int,
        default=DEFAULT_P2_PRO_CAPTURE_WIDTH,
        help="Requested V4L2 capture width.",
    )
    parser.add_argument(
        "--capture-height",
        type=int,
        default=DEFAULT_P2_PRO_CAPTURE_HEIGHT,
        help="Requested V4L2 capture height.",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=DEFAULT_P2_PRO_FPS,
        help="Requested capture rate.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="HTTP bind host for the thermal test endpoint.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8092,
        help="HTTP bind port for the thermal test endpoint.",
    )
    return parser.parse_args()


def build_handler(store: ThermalFrameStore):
    class ThermalRequestHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed_url = urlsplit(self.path)
            query = parse_qs(parsed_url.query)
            palette = resolve_palette(query.get("palette", ["grayscale"])[0])
            frame, service_state = store.snapshot()
            health = build_service_health_snapshot(frame, service_state)

            if parsed_url.path == "/healthz":
                payload = {
                    "ok": health["state"] in {"connected", "streaming"},
                    "updatedAtMs": service_state["updatedAtMs"],
                    "frameLayout": frame.metadata.frame_layout if frame else None,
                    "health": health,
                }
                self._send_json(payload, HTTPStatus.OK)
                return

            if parsed_url.path == "/meta.json":
                if frame is None:
                    self._send_json(
                        {
                            "ok": False,
                            "updatedAtMs": service_state["updatedAtMs"],
                            "health": health,
                        },
                        HTTPStatus.SERVICE_UNAVAILABLE,
                    )
                    return
                payload = build_meta_payload(
                    frame,
                    service_state=service_state,
                    health=health,
                    palette=palette,
                )
                self._send_json(payload, HTTPStatus.OK)
                return

            if parsed_url.path == "/status.json":
                payload = build_status_payload(
                    frame,
                    service_state=service_state,
                    health=health,
                    palette=palette,
                )
                self._send_json(payload, HTTPStatus.OK)
                return

            if parsed_url.path == "/metrics.json":
                if frame is None:
                    self._send_json(
                        {
                            "ok": False,
                            "updatedAtMs": service_state["updatedAtMs"],
                            "health": health,
                        },
                        HTTPStatus.SERVICE_UNAVAILABLE,
                    )
                    return
                payload = build_metrics_payload(
                    frame,
                    service_state=service_state,
                    health=health,
                    palette=palette,
                )
                self._send_json(payload, HTTPStatus.OK)
                return

            if parsed_url.path == "/display/latest.png":
                if frame is None:
                    self.send_error(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "No display frame available.",
                    )
                    return
                self._send_bytes(frame.display_png_bytes, "image/png")
                return

            if parsed_url.path in ("/thermal/latest.png", "/thermal_display/latest.png"):
                if frame is None or frame.normalized_gray_u8 is None:
                    self.send_error(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "No thermal frame available.",
                    )
                    return
                if palette == "grayscale" and frame.normalized_png_bytes is not None:
                    self._send_bytes(frame.normalized_png_bytes, "image/png")
                    return
                rendered = render_thermal_display_frame(frame, palette=palette)
                self._send_bytes(encode_png_bytes(rendered), "image/png")
                return

            if parsed_url.path in ("/thermal/raw16le.bin", "/thermal_raw/latest.bin"):
                if frame is None or frame.raw16le_bytes is None:
                    self.send_error(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "No raw thermal plane available.",
                    )
                    return
                extra_headers = {
                    "X-Thermal-Service-Session-Id": str(health["serviceSessionId"]),
                    "X-Thermal-Frame-Index": str(frame.metadata.frame_index),
                    "X-Thermal-Timestamp-Ms": str(frame.metadata.timestamp_ms),
                    "X-Thermal-Monotonic-Ns": str(frame.metadata.monotonic_timestamp_ns),
                    "X-Thermal-Capture-Age-Ms": f"{resolve_capture_age_ms(frame):.2f}",
                    "X-Thermal-Capture-Interval-Ms": str(
                        frame.metadata.capture_interval_ms or 0
                    ),
                    "X-Thermal-Capture-Fps-Observed": str(
                        frame.metadata.capture_fps_observed or 0
                    ),
                    "X-Thermal-Health-State": str(health["state"]),
                    "X-Thermal-Raw-Width": str(frame.metadata.raw_width or 0),
                    "X-Thermal-Raw-Height": str(frame.metadata.raw_height or 0),
                    "X-Thermal-Raw-Format": str(frame.metadata.raw_encoding or ""),
                    "X-Thermal-Raw-Endianness": "little",
                    "X-Thermal-Min-Celsius": str(frame.metadata.min_celsius or 0),
                    "X-Thermal-Max-Celsius": str(frame.metadata.max_celsius or 0),
                    "X-Thermal-Avg-Celsius": str(frame.metadata.avg_celsius or 0),
                    "X-Thermal-Center-Celsius": str(frame.metadata.center_celsius or 0),
                }
                self._send_bytes(
                    frame.raw16le_bytes,
                    "application/octet-stream",
                    extra_headers=extra_headers,
                )
                return

            if parsed_url.path == "/stream.mjpeg":
                self._stream_mjpeg(store, palette=palette)
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Unknown endpoint.")

        def log_message(self, format: str, *args: object) -> None:
            print(
                "[p2-pro-thermal-server]",
                self.address_string(),
                format % args,
            )

        def _send_json(self, payload: dict, status: HTTPStatus) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(
            self,
            body: bytes,
            content_type: str,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for key, value in extra_headers.items():
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _stream_mjpeg(self, store: ThermalFrameStore, *, palette: str) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header(
                "Content-Type",
                f"multipart/x-mixed-replace; boundary={MJPEG_BOUNDARY}",
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()

            last_frame_index: int | None = None
            store.increment_stream_clients()
            try:
                while True:
                    frame, service_state = store.wait_for_next_frame(
                        last_frame_index=last_frame_index,
                        timeout_seconds=1.0,
                    )
                    health = build_service_health_snapshot(frame, service_state)
                    if frame is None or frame.metadata.frame_index == last_frame_index:
                        continue

                    rendered = render_thermal_display_frame(frame, palette=palette)
                    jpeg_bytes = encode_jpeg_bytes(rendered)
                    capture_age_ms = resolve_capture_age_ms(frame)
                    last_frame_index = frame.metadata.frame_index
                    part_headers = [
                        f"--{MJPEG_BOUNDARY}",
                        "Content-Type: image/jpeg",
                        f"Content-Length: {len(jpeg_bytes)}",
                        f"X-Thermal-Service-Session-Id: {health['serviceSessionId']}",
                        f"X-Thermal-Frame-Index: {frame.metadata.frame_index}",
                        f"X-Thermal-Timestamp-Ms: {frame.metadata.timestamp_ms}",
                        f"X-Thermal-Monotonic-Ns: {frame.metadata.monotonic_timestamp_ns}",
                        f"X-Thermal-Capture-Age-Ms: {capture_age_ms:.2f}",
                        f"X-Thermal-Capture-Interval-Ms: {frame.metadata.capture_interval_ms or 0}",
                        f"X-Thermal-Capture-Fps-Observed: {frame.metadata.capture_fps_observed or 0}",
                        f"X-Thermal-Palette: {palette}",
                        f"X-Thermal-Health-State: {health['state']}",
                        f"X-Thermal-Min-Celsius: {frame.metadata.min_celsius or 0}",
                        f"X-Thermal-Max-Celsius: {frame.metadata.max_celsius or 0}",
                        f"X-Thermal-Avg-Celsius: {frame.metadata.avg_celsius or 0}",
                        f"X-Thermal-Center-Celsius: {frame.metadata.center_celsius or 0}",
                        f"X-Thermal-Active-Clients: {service_state['activeStreamClients']}",
                        f"X-Thermal-Frame-Width: {frame.metadata.display_width}",
                        f"X-Thermal-Frame-Height: {frame.metadata.display_height}",
                        "",
                        "",
                    ]
                    self.wfile.write("\r\n".join(part_headers).encode("utf-8"))
                    self.wfile.write(jpeg_bytes)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                store.decrement_stream_clients()

    return ThermalRequestHandler


def capture_loop(
    camera: P2ProThermalCamera,
    store: ThermalFrameStore,
    stop_event: threading.Event,
) -> None:
    while not stop_event.is_set():
        try:
            frame = camera.read_frame()
            store.update_frame(frame, camera_runtime_state=camera.get_runtime_state())
        except Exception as error:  # noqa: BLE001
            store.update_error(
                str(error),
                camera_runtime_state=camera.get_runtime_state(),
            )
            time.sleep(CAPTURE_RETRY_DELAY_SECONDS)


def build_service_health_snapshot(
    frame: P2ProThermalFrame | None,
    service_state: dict[str, Any],
) -> dict[str, Any]:
    camera_runtime_state = service_state["cameraRuntimeState"]
    device_present = bool(camera_runtime_state.get("devicePresent"))
    capture_open = bool(camera_runtime_state.get("captureOpen"))
    capture_age_ms = round(resolve_capture_age_ms(frame), 2) if frame else None
    stale_after_ms = round(resolve_stale_after_ms(frame, camera_runtime_state), 2)
    if frame is None:
        state = "connected" if device_present and service_state["lastError"] is None else "error"
    elif capture_age_ms is not None and capture_age_ms > stale_after_ms:
        state = "stale" if device_present else "error"
    else:
        state = "streaming"

    return {
        "state": state,
        "devicePresent": device_present,
        "captureOpen": capture_open,
        "captureAgeMs": capture_age_ms,
        "staleAfterMs": stale_after_ms,
        "lastFrameAtMs": service_state["lastFrameAtMs"],
        "lastErrorAtMs": service_state["lastErrorAtMs"],
        "lastErrorText": service_state["lastError"],
        "captureErrorCount": service_state["captureErrorCount"],
        "consecutiveErrorCount": service_state["consecutiveErrorCount"],
        "activeStreamClients": service_state["activeStreamClients"],
        "serviceStartedAtMs": service_state["serviceStartedAtMs"],
        "serviceUptimeMs": round(
            (time.monotonic_ns() - service_state["serviceStartedMonotonicNs"])
            / 1_000_000.0,
            2,
        ),
        "serviceSessionId": service_state["serviceSessionId"],
        "reconnectAttemptCount": camera_runtime_state.get("reconnectAttemptCount", 0),
        "openCount": camera_runtime_state.get("openCount", 0),
        "requestedWidth": camera_runtime_state.get("requestedWidth"),
        "requestedHeight": camera_runtime_state.get("requestedHeight"),
        "requestedFps": camera_runtime_state.get("requestedFps"),
        "devicePath": camera_runtime_state.get("devicePath"),
    }


def build_meta_payload(
    frame: P2ProThermalFrame,
    *,
    service_state: dict[str, Any],
    health: dict[str, Any],
    palette: str,
) -> dict:
    camera_runtime_state = service_state["cameraRuntimeState"]
    source_payload = build_source_payload(
        frame,
        camera_runtime_state=camera_runtime_state,
        palette=palette,
    )
    geometry_payload = build_geometry_payload(
        frame,
        camera_runtime_state=camera_runtime_state,
    )
    return {
        "ok": True,
        "serviceSessionId": health["serviceSessionId"],
        "updatedAtMs": service_state["updatedAtMs"],
        "health": health,
        "endpoints": {
            "health": "/healthz",
            "metadata": "/meta.json",
            "status": "/status.json",
            "metrics": "/metrics.json",
            "thermalDisplayPng": "/thermal_display/latest.png",
            "thermalRawBin": "/thermal_raw/latest.bin",
            "mjpegStream": f"/stream.mjpeg?palette={palette}",
        },
        "source": source_payload,
        "geometry": geometry_payload,
        "registration": build_registration_payload(
            service_session_id=health["serviceSessionId"],
            source_payload=source_payload,
            geometry_payload=geometry_payload,
        ),
        "thermalDisplay": {
            "width": frame.metadata.display_width,
            "height": frame.metadata.display_height,
            "format": "gray8",
            "selectedOutputFormat": "gray8" if palette == "grayscale" else "colorized_jpeg_or_png",
            "defaultPalette": "grayscale",
            "supportedPalettes": ["grayscale", "inferno"],
            "selectedPalette": palette,
        },
        "thermalRaw": {
            "width": frame.metadata.raw_width,
            "height": frame.metadata.raw_height,
            "format": frame.metadata.raw_encoding,
            "bytesPerFrame": len(frame.raw16le_bytes) if frame.raw16le_bytes else None,
            "endianness": "little",
            "temperatureFormulaCelsius": "(raw_word / 64.0) - 273.15",
        },
        "timing": {
            "serviceSessionId": health["serviceSessionId"],
            "frameIndexScope": "per_service_session",
            "frameIndexMonotonic": True,
            "frameIndexResetsOnServiceRestart": True,
            "timestampMsSource": "time.time() wall clock at frame parse time",
            "monotonicTimestampNsSource": "time.monotonic_ns() after successful capture read",
            "captureAgeMsClock": "service monotonic clock",
            "captureAgeMsFormula": "(time.monotonic_ns() - frame.monotonicTimestampNs) / 1_000_000.0",
            "recommendedAlignmentField": "monotonicTimestampNs",
            "requestedCadenceFps": health["requestedFps"],
        },
        "frame": {
            "frameIndex": frame.metadata.frame_index,
            "timestampMs": frame.metadata.timestamp_ms,
            "monotonicTimestampNs": frame.metadata.monotonic_timestamp_ns,
            "captureAgeMs": round(resolve_capture_age_ms(frame), 2),
            "captureIntervalMs": frame.metadata.capture_interval_ms,
            "captureFpsObserved": frame.metadata.capture_fps_observed,
            "minCelsius": frame.metadata.min_celsius,
            "maxCelsius": frame.metadata.max_celsius,
            "avgCelsius": frame.metadata.avg_celsius,
            "centerCelsius": frame.metadata.center_celsius,
        },
        "metadata": {
            "frameIndex": frame.metadata.frame_index,
            "timestampMs": frame.metadata.timestamp_ms,
            "monotonicTimestampNs": frame.metadata.monotonic_timestamp_ns,
            "captureAgeMs": round(resolve_capture_age_ms(frame), 2),
            "captureIntervalMs": frame.metadata.capture_interval_ms,
            "captureFpsObserved": frame.metadata.capture_fps_observed,
            "minCelsius": frame.metadata.min_celsius,
            "maxCelsius": frame.metadata.max_celsius,
            "avgCelsius": frame.metadata.avg_celsius,
            "centerCelsius": frame.metadata.center_celsius,
        },
        "thermal": frame.metadata.to_dict(),
    }


def build_metrics_payload(
    frame: P2ProThermalFrame,
    *,
    service_state: dict[str, Any],
    health: dict[str, Any],
    palette: str,
) -> dict:
    return {
        "ok": True,
        "serviceSessionId": health["serviceSessionId"],
        "updatedAtMs": service_state["updatedAtMs"],
        "health": health,
        "healthState": health["state"],
        "frameIndex": frame.metadata.frame_index,
        "timestampMs": frame.metadata.timestamp_ms,
        "monotonicTimestampNs": frame.metadata.monotonic_timestamp_ns,
        "captureAgeMs": round(resolve_capture_age_ms(frame), 2),
        "captureIntervalMs": frame.metadata.capture_interval_ms,
        "captureFpsObserved": frame.metadata.capture_fps_observed,
        "displayWidth": frame.metadata.display_width,
        "displayHeight": frame.metadata.display_height,
        "rawWidth": frame.metadata.raw_width,
        "rawHeight": frame.metadata.raw_height,
        "selectedPalette": palette,
        "activeStreamClients": service_state["activeStreamClients"],
    }


def build_status_payload(
    frame: P2ProThermalFrame | None,
    *,
    service_state: dict[str, Any],
    health: dict[str, Any],
    palette: str,
) -> dict:
    camera_runtime_state = service_state["cameraRuntimeState"]
    source_payload = build_source_payload(
        frame,
        camera_runtime_state=camera_runtime_state,
        palette=palette,
    )
    geometry_payload = build_geometry_payload(
        frame,
        camera_runtime_state=camera_runtime_state,
    )
    return {
        "ok": health["state"] in {"connected", "streaming"},
        "serviceSessionId": health["serviceSessionId"],
        "updatedAtMs": service_state["updatedAtMs"],
        "healthState": health["state"],
        "health": {
            "state": health["state"],
            "captureAgeMs": health["captureAgeMs"],
            "staleAfterMs": health["staleAfterMs"],
            "captureErrorCount": health["captureErrorCount"],
            "consecutiveErrorCount": health["consecutiveErrorCount"],
            "reconnectAttemptCount": health["reconnectAttemptCount"],
            "activeStreamClients": health["activeStreamClients"],
            "devicePresent": health["devicePresent"],
            "captureOpen": health["captureOpen"],
            "lastErrorText": health["lastErrorText"],
        },
        "source": source_payload,
        "geometry": geometry_payload,
        "registration": build_registration_payload(
            service_session_id=health["serviceSessionId"],
            source_payload=source_payload,
            geometry_payload=geometry_payload,
        ),
        "frame": {
            "frameIndex": frame.metadata.frame_index if frame else None,
            "timestampMs": frame.metadata.timestamp_ms if frame else None,
            "monotonicTimestampNs": frame.metadata.monotonic_timestamp_ns if frame else None,
            "captureAgeMs": round(resolve_capture_age_ms(frame), 2)
            if frame is not None
            else None,
            "captureIntervalMs": frame.metadata.capture_interval_ms if frame else None,
            "captureFpsObserved": frame.metadata.capture_fps_observed if frame else None,
            "displayWidth": frame.metadata.display_width if frame else None,
            "displayHeight": frame.metadata.display_height if frame else None,
            "rawWidth": frame.metadata.raw_width if frame else None,
            "rawHeight": frame.metadata.raw_height if frame else None,
        },
    }


def build_source_payload(
    frame: P2ProThermalFrame | None,
    *,
    camera_runtime_state: dict[str, Any],
    palette: str,
) -> dict[str, Any]:
    return {
        "devicePath": camera_runtime_state.get("devicePath"),
        "transport": "uvc_v4l2",
        "sourceMode": resolve_source_mode(frame),
        "frameLayout": frame.metadata.frame_layout if frame else None,
        "selectedPalette": palette,
        "defaultPalette": "grayscale",
        "paletteScope": "request_scoped",
        "rawAvailable": bool(frame is not None and frame.raw16le_bytes is not None),
        "rawEncoding": frame.metadata.raw_encoding if frame else None,
    }


def build_geometry_payload(
    frame: P2ProThermalFrame | None,
    *,
    camera_runtime_state: dict[str, Any],
) -> dict[str, Any]:
    frame_layout = frame.metadata.frame_layout if frame else None
    is_split_layout = frame_layout == "split_display_plus_raw"

    return {
        "captureWidth": frame.metadata.capture_width
        if frame is not None
        else camera_runtime_state.get("requestedWidth"),
        "captureHeight": frame.metadata.capture_height
        if frame is not None
        else camera_runtime_state.get("requestedHeight"),
        "displayWidth": frame.metadata.display_width if frame is not None else None,
        "displayHeight": frame.metadata.display_height if frame is not None else None,
        "rawWidth": frame.metadata.raw_width if frame is not None else None,
        "rawHeight": frame.metadata.raw_height if frame is not None else None,
        "frameLayout": frame_layout,
        "displayOrigin": "top_left",
        "splitStructure": {
            "axis": "vertical_halves" if is_split_layout else None,
            "displayPlaneRegion": "top_half"
            if is_split_layout
            else ("full_frame" if frame_layout == "display_only" else None),
            "rawPlaneRegion": "bottom_half" if is_split_layout else None,
            "planeOrderAssumption": "top_display_bottom_raw"
            if is_split_layout
            else None,
        },
        "orientation": {
            "serverTransformApplied": "none",
            "rotationDegreesClockwise": 0,
            "mirroredHorizontally": False,
            "flippedVertically": False,
            "opticalOrientationCalibrated": False,
            "reference": "capture_native_uncalibrated",
            "notes": (
                "Server preserves capture-native orientation and applies no "
                "mirror, flip, or rotation correction."
            ),
        },
    }


def build_registration_payload(
    *,
    service_session_id: str,
    source_payload: dict[str, Any],
    geometry_payload: dict[str, Any],
) -> dict[str, Any]:
    split_structure = geometry_payload.get("splitStructure") or {}
    orientation = geometry_payload.get("orientation") or {}
    return {
        "serviceSessionId": service_session_id,
        "primaryTimingField": "frame.monotonicTimestampNs",
        "restartBoundaryField": "serviceSessionId",
        "frameIndexScope": "per_service_session",
        "sourceMode": source_payload.get("sourceMode"),
        "frameLayout": geometry_payload.get("frameLayout"),
        "displayPlaneRegion": split_structure.get("displayPlaneRegion"),
        "rawPlaneRegion": split_structure.get("rawPlaneRegion"),
        "orientationReference": orientation.get("reference"),
        "serverTransformApplied": orientation.get("serverTransformApplied"),
        "recommendedDisplayEndpoint": "/stream.mjpeg?palette=grayscale",
        "recommendedDisplayInterpretation": "display_plane_gray8_for_manual_alignment",
        "recommendedRawEndpoint": "/thermal_raw/latest.bin",
        "recommendedRawInterpretation": "raw_plane_uint16_le_kelvin_x64_for_future_fusion",
        "debugPalette": "inferno",
    }


def resolve_source_mode(frame: P2ProThermalFrame | None) -> str:
    if frame is None:
        return "uvc_pending_first_frame"
    if frame.metadata.frame_layout == "split_display_plus_raw":
        return "uvc_split_display_plus_raw"
    return "uvc_display_only"


def resolve_capture_age_ms(frame: P2ProThermalFrame) -> float:
    return max(
        0.0,
        (time.monotonic_ns() - frame.metadata.monotonic_timestamp_ns) / 1_000_000.0,
    )


def resolve_palette(raw_palette: str) -> str:
    palette = raw_palette.strip().lower()
    if palette in {"grayscale", "inferno"}:
        return palette
    return "grayscale"


def resolve_stale_after_ms(
    frame: P2ProThermalFrame | None,
    camera_runtime_state: dict[str, Any],
) -> float:
    capture_interval_ms = frame.metadata.capture_interval_ms if frame else None
    if capture_interval_ms is None:
        requested_fps = camera_runtime_state.get("requestedFps")
        if isinstance(requested_fps, (int, float)) and requested_fps > 0:
            capture_interval_ms = 1000.0 / float(requested_fps)
    if capture_interval_ms is None or capture_interval_ms <= 0:
        return MIN_STALE_AFTER_MS
    return max(MIN_STALE_AFTER_MS, capture_interval_ms * STALE_AFTER_FRAME_MULTIPLIER)


def main() -> int:
    args = parse_args()
    camera = P2ProThermalCamera(
        device_path=args.device_path,
        capture_width=args.capture_width,
        capture_height=args.capture_height,
        fps=args.fps,
    )
    store = ThermalFrameStore()
    store.camera_runtime_state = camera.get_runtime_state()
    stop_event = threading.Event()
    worker = threading.Thread(
        target=capture_loop,
        args=(camera, store, stop_event),
        daemon=True,
    )
    worker.start()

    server = ThreadingHTTPServer(
        (args.host, args.port),
        build_handler(store),
    )
    print(
        f"[p2-pro-thermal-server] listening on http://{args.host}:{args.port}",
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()
        camera.close()
        worker.join(timeout=2.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
