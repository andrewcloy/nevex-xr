#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time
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


class ThermalFrameStore:
    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.latest_frame: P2ProThermalFrame | None = None
        self.last_error: str | None = None
        self.updated_at_ms: int | None = None
        self.active_stream_clients = 0

    def update_frame(self, frame: P2ProThermalFrame) -> None:
        with self.condition:
            self.latest_frame = frame
            self.last_error = None
            self.updated_at_ms = int(time.time() * 1000)
            self.condition.notify_all()

    def update_error(self, message: str) -> None:
        with self.condition:
            self.last_error = message
            self.updated_at_ms = int(time.time() * 1000)
            self.condition.notify_all()

    def snapshot(
        self,
    ) -> tuple[P2ProThermalFrame | None, str | None, int | None, int]:
        with self.condition:
            return (
                self.latest_frame,
                self.last_error,
                self.updated_at_ms,
                self.active_stream_clients,
            )

    def wait_for_next_frame(
        self,
        *,
        last_frame_index: int | None,
        timeout_seconds: float,
    ) -> tuple[P2ProThermalFrame | None, str | None, int | None, int]:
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
                self.last_error,
                self.updated_at_ms,
                self.active_stream_clients,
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
            frame, last_error, updated_at_ms, active_stream_clients = store.snapshot()

            if parsed_url.path == "/healthz":
                payload = {
                    "ok": frame is not None and last_error is None,
                    "lastError": last_error,
                    "updatedAtMs": updated_at_ms,
                    "frameLayout": frame.metadata.frame_layout if frame else None,
                    "activeStreamClients": active_stream_clients,
                }
                self._send_json(payload, HTTPStatus.OK)
                return

            if parsed_url.path == "/meta.json":
                if frame is None:
                    self._send_json(
                        {
                            "ok": False,
                            "lastError": last_error,
                            "updatedAtMs": updated_at_ms,
                            "activeStreamClients": active_stream_clients,
                        },
                        HTTPStatus.SERVICE_UNAVAILABLE,
                    )
                    return
                payload = build_meta_payload(
                    frame,
                    updated_at_ms=updated_at_ms,
                    active_stream_clients=active_stream_clients,
                    palette=palette,
                )
                self._send_json(payload, HTTPStatus.OK)
                return

            if parsed_url.path == "/metrics.json":
                if frame is None:
                    self._send_json(
                        {
                            "ok": False,
                            "lastError": last_error,
                            "updatedAtMs": updated_at_ms,
                            "activeStreamClients": active_stream_clients,
                        },
                        HTTPStatus.SERVICE_UNAVAILABLE,
                    )
                    return
                payload = build_metrics_payload(
                    frame,
                    updated_at_ms=updated_at_ms,
                    active_stream_clients=active_stream_clients,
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
                self._send_bytes(frame.raw16le_bytes, "application/octet-stream")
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

        def _send_bytes(self, body: bytes, content_type: str) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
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
                    frame, _, _, active_stream_clients = store.wait_for_next_frame(
                        last_frame_index=last_frame_index,
                        timeout_seconds=1.0,
                    )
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
                        f"X-Thermal-Frame-Index: {frame.metadata.frame_index}",
                        f"X-Thermal-Timestamp-Ms: {frame.metadata.timestamp_ms}",
                        f"X-Thermal-Monotonic-Ns: {frame.metadata.monotonic_timestamp_ns}",
                        f"X-Thermal-Capture-Age-Ms: {capture_age_ms:.2f}",
                        f"X-Thermal-Capture-Fps-Observed: {frame.metadata.capture_fps_observed or 0}",
                        f"X-Thermal-Palette: {palette}",
                        f"X-Thermal-Min-Celsius: {frame.metadata.min_celsius or 0}",
                        f"X-Thermal-Max-Celsius: {frame.metadata.max_celsius or 0}",
                        f"X-Thermal-Avg-Celsius: {frame.metadata.avg_celsius or 0}",
                        f"X-Thermal-Center-Celsius: {frame.metadata.center_celsius or 0}",
                        f"X-Thermal-Active-Clients: {active_stream_clients}",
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
            store.update_frame(frame)
        except Exception as error:  # noqa: BLE001
            store.update_error(str(error))
            time.sleep(0.5)


def build_meta_payload(
    frame: P2ProThermalFrame,
    *,
    updated_at_ms: int | None,
    active_stream_clients: int,
    palette: str,
) -> dict:
    return {
        "ok": True,
        "updatedAtMs": updated_at_ms,
        "activeStreamClients": active_stream_clients,
        "endpoints": {
            "health": "/healthz",
            "metadata": "/meta.json",
            "metrics": "/metrics.json",
            "thermalDisplayPng": "/thermal_display/latest.png",
            "thermalRawBin": "/thermal_raw/latest.bin",
            "mjpegStream": f"/stream.mjpeg?palette={palette}",
        },
        "thermalDisplay": {
            "width": frame.metadata.display_width,
            "height": frame.metadata.display_height,
            "format": "gray8",
            "defaultPalette": "grayscale",
            "selectedPalette": palette,
        },
        "thermalRaw": {
            "width": frame.metadata.raw_width,
            "height": frame.metadata.raw_height,
            "format": frame.metadata.raw_encoding,
            "bytesPerFrame": len(frame.raw16le_bytes) if frame.raw16le_bytes else None,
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
    updated_at_ms: int | None,
    active_stream_clients: int,
) -> dict:
    return {
        "ok": True,
        "updatedAtMs": updated_at_ms,
        "frameIndex": frame.metadata.frame_index,
        "captureAgeMs": round(resolve_capture_age_ms(frame), 2),
        "captureIntervalMs": frame.metadata.capture_interval_ms,
        "captureFpsObserved": frame.metadata.capture_fps_observed,
        "activeStreamClients": active_stream_clients,
    }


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


def main() -> int:
    args = parse_args()
    camera = P2ProThermalCamera(
        device_path=args.device_path,
        capture_width=args.capture_width,
        capture_height=args.capture_height,
        fps=args.fps,
    )
    store = ThermalFrameStore()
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
