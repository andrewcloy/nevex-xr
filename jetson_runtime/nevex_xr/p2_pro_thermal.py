from __future__ import annotations

from dataclasses import asdict, dataclass
import os
import time
from typing import Any

import cv2
import numpy as np

DEFAULT_P2_PRO_DEVICE_PATH = "/dev/video2"
DEFAULT_P2_PRO_CAPTURE_WIDTH = 256
DEFAULT_P2_PRO_CAPTURE_HEIGHT = 384
DEFAULT_P2_PRO_FPS = 25.0
RAW_WORD_TO_CELSIUS_SCALE = 64.0
RAW_WORD_TO_CELSIUS_OFFSET = 273.15


@dataclass(frozen=True)
class P2ProThermalMetadata:
    device_path: str
    frame_index: int
    timestamp_ms: int
    monotonic_timestamp_ns: int
    capture_width: int
    capture_height: int
    display_width: int
    display_height: int
    raw_width: int | None
    raw_height: int | None
    frame_layout: str
    raw_encoding: str | None
    capture_interval_ms: float | None
    capture_fps_observed: float | None
    min_celsius: float | None
    max_celsius: float | None
    avg_celsius: float | None
    center_celsius: float | None
    raw_min_word: int | None
    raw_max_word: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class P2ProThermalFrame:
    metadata: P2ProThermalMetadata
    display_bgr: np.ndarray
    normalized_gray_u8: np.ndarray | None
    raw_words_u16: np.ndarray | None
    display_png_bytes: bytes
    normalized_png_bytes: bytes | None
    raw16le_bytes: bytes | None


class P2ProThermalCamera:
    def __init__(
        self,
        *,
        device_path: str = DEFAULT_P2_PRO_DEVICE_PATH,
        capture_width: int = DEFAULT_P2_PRO_CAPTURE_WIDTH,
        capture_height: int = DEFAULT_P2_PRO_CAPTURE_HEIGHT,
        fps: float = DEFAULT_P2_PRO_FPS,
    ) -> None:
        self.device_path = device_path
        self.capture_width = capture_width
        self.capture_height = capture_height
        self.fps = fps
        self.frame_index = 0
        self.capture: cv2.VideoCapture | None = None
        self.last_monotonic_timestamp_ns: int | None = None
        self.last_successful_frame_monotonic_ns: int | None = None
        self.capture_fps_observed: float | None = None
        self.reconnect_attempt_count = 0
        self.open_count = 0
        self.last_error_text: str | None = None

    def open(self) -> None:
        if self.capture is not None and self.capture.isOpened():
            return

        if self.capture is not None:
            self.close(reset_timing=False)

        if not self.is_device_present():
            self.last_error_text = (
                f"Thermal capture device {self.device_path} is not present."
            )
            raise RuntimeError(self.last_error_text)

        capture = cv2.VideoCapture(self.device_path, cv2.CAP_V4L)
        if not capture.isOpened():
            self.last_error_text = (
                f"Could not open thermal capture device {self.device_path}."
            )
            capture.release()
            raise RuntimeError(self.last_error_text)

        # Jetson's OpenCV build expects this property as a numeric value.
        capture.set(cv2.CAP_PROP_CONVERT_RGB, 0.0)
        capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"YUYV"))
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.capture_width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.capture_height)
        capture.set(cv2.CAP_PROP_FPS, self.fps)
        self.capture = capture
        self.open_count += 1
        self.last_error_text = None

    def close(self, *, reset_timing: bool = False) -> None:
        if self.capture is not None:
            self.capture.release()
            self.capture = None
        if reset_timing:
            self.last_monotonic_timestamp_ns = None
            self.last_successful_frame_monotonic_ns = None
            self.capture_fps_observed = None

    def is_device_present(self) -> bool:
        return os.path.exists(self.device_path)

    def is_capture_open(self) -> bool:
        return self.capture is not None and self.capture.isOpened()

    def get_runtime_state(self) -> dict[str, Any]:
        return {
            "devicePath": self.device_path,
            "devicePresent": self.is_device_present(),
            "captureOpen": self.is_capture_open(),
            "requestedWidth": self.capture_width,
            "requestedHeight": self.capture_height,
            "requestedFps": self.fps,
            "openCount": self.open_count,
            "reconnectAttemptCount": self.reconnect_attempt_count,
            "lastErrorText": self.last_error_text,
        }

    def _reset_after_failure(self, message: str) -> None:
        self.reconnect_attempt_count += 1
        self.last_error_text = message
        self.close(reset_timing=True)

    def read_frame(self) -> P2ProThermalFrame:
        try:
            self.open()
        except Exception as error:  # noqa: BLE001
            self._reset_after_failure(str(error))
            raise
        assert self.capture is not None
        ok, frame = self.capture.read()
        if not ok or frame is None:
            message = (
                f"Could not read a thermal frame from {self.device_path}."
            )
            if not self.is_device_present():
                message = (
                    f"Thermal capture device {self.device_path} disappeared during capture."
                )
            self._reset_after_failure(message)
            raise RuntimeError(message)

        monotonic_timestamp_ns = time.monotonic_ns()
        capture_interval_ms = None
        if self.last_monotonic_timestamp_ns is not None:
            capture_interval_ms = (
                monotonic_timestamp_ns - self.last_monotonic_timestamp_ns
            ) / 1_000_000.0
            self.capture_fps_observed = update_observed_fps(
                self.capture_fps_observed,
                capture_interval_ms,
            )
        self.last_monotonic_timestamp_ns = monotonic_timestamp_ns
        self.last_successful_frame_monotonic_ns = monotonic_timestamp_ns
        self.last_error_text = None
        parsed_frame = parse_p2_pro_frame(
            frame,
            device_path=self.device_path,
            frame_index=self.frame_index,
            monotonic_timestamp_ns=monotonic_timestamp_ns,
            capture_interval_ms=capture_interval_ms,
            capture_fps_observed=self.capture_fps_observed,
        )
        self.frame_index += 1
        return parsed_frame


def parse_p2_pro_frame(
    frame: np.ndarray,
    *,
    device_path: str,
    frame_index: int,
    monotonic_timestamp_ns: int,
    capture_interval_ms: float | None,
    capture_fps_observed: float | None,
) -> P2ProThermalFrame:
    if frame.ndim != 3 or frame.shape[2] != 2:
        raise RuntimeError(
            f"Expected an unconverted YUYV frame with shape HxWx2, received {frame.shape}."
        )

    capture_height, capture_width, _ = frame.shape
    timestamp_ms = int(time.time() * 1000)
    display_plane, raw_plane = split_p2_pro_planes(frame)
    display_height, display_width, _ = display_plane.shape
    display_bgr = cv2.cvtColor(display_plane, cv2.COLOR_YUV2BGR_YUYV)
    display_png_bytes = encode_png_bytes(display_bgr)

    raw_words_u16: np.ndarray | None = None
    normalized_gray_u8: np.ndarray | None = None
    normalized_png_bytes: bytes | None = None
    raw16le_bytes: bytes | None = None
    min_celsius: float | None = None
    max_celsius: float | None = None
    avg_celsius: float | None = None
    center_celsius: float | None = None
    raw_min_word: int | None = None
    raw_max_word: int | None = None
    raw_width: int | None = None
    raw_height: int | None = None
    raw_encoding: str | None = None
    frame_layout = "display_only"

    if raw_plane is not None:
        frame_layout = "split_display_plus_raw"
        raw_words_u16 = decode_raw_words(raw_plane)
        normalized_gray_u8 = normalize_raw_words(raw_words_u16)
        normalized_png_bytes = encode_png_bytes(normalized_gray_u8)
        raw16le_bytes = raw_words_u16.astype("<u2").tobytes()
        raw_width = int(raw_words_u16.shape[1])
        raw_height = int(raw_words_u16.shape[0])
        raw_encoding = "uint16_le_kelvin_x64"
        raw_min_word = int(raw_words_u16.min())
        raw_max_word = int(raw_words_u16.max())
        thermal_celsius = raw_words_to_celsius(raw_words_u16)
        min_celsius = round(float(thermal_celsius.min()), 2)
        max_celsius = round(float(thermal_celsius.max()), 2)
        avg_celsius = round(float(thermal_celsius.mean()), 2)
        center_celsius = round(
            float(thermal_celsius[thermal_celsius.shape[0] // 2, thermal_celsius.shape[1] // 2]),
            2,
        )

    metadata = P2ProThermalMetadata(
        device_path=device_path,
        frame_index=frame_index,
        timestamp_ms=timestamp_ms,
        monotonic_timestamp_ns=monotonic_timestamp_ns,
        capture_width=int(capture_width),
        capture_height=int(capture_height),
        display_width=int(display_width),
        display_height=int(display_height),
        raw_width=raw_width,
        raw_height=raw_height,
        frame_layout=frame_layout,
        raw_encoding=raw_encoding,
        capture_interval_ms=round(capture_interval_ms, 2)
        if capture_interval_ms is not None
        else None,
        capture_fps_observed=round(capture_fps_observed, 2)
        if capture_fps_observed is not None
        else None,
        min_celsius=min_celsius,
        max_celsius=max_celsius,
        avg_celsius=avg_celsius,
        center_celsius=center_celsius,
        raw_min_word=raw_min_word,
        raw_max_word=raw_max_word,
    )
    return P2ProThermalFrame(
        metadata=metadata,
        display_bgr=display_bgr,
        normalized_gray_u8=normalized_gray_u8,
        raw_words_u16=raw_words_u16,
        display_png_bytes=display_png_bytes,
        normalized_png_bytes=normalized_png_bytes,
        raw16le_bytes=raw16le_bytes,
    )


def split_p2_pro_planes(frame: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]:
    height = frame.shape[0]
    if height == DEFAULT_P2_PRO_CAPTURE_HEIGHT:
        return np.array_split(frame, 2)
    return frame, None


def decode_raw_words(raw_plane: np.ndarray) -> np.ndarray:
    low_byte = raw_plane[:, :, 0].astype(np.uint16)
    high_byte = raw_plane[:, :, 1].astype(np.uint16)
    return low_byte + (high_byte << 8)


def normalize_raw_words(raw_words_u16: np.ndarray) -> np.ndarray:
    raw_min = int(raw_words_u16.min())
    raw_max = int(raw_words_u16.max())
    if raw_max <= raw_min:
        return np.zeros(raw_words_u16.shape, dtype=np.uint8)
    scaled = ((raw_words_u16.astype(np.float32) - raw_min) * 255.0) / (
        raw_max - raw_min
    )
    return scaled.astype(np.uint8)


def raw_words_to_celsius(raw_words_u16: np.ndarray) -> np.ndarray:
    return (
        raw_words_u16.astype(np.float32) / RAW_WORD_TO_CELSIUS_SCALE
    ) - RAW_WORD_TO_CELSIUS_OFFSET


def render_thermal_display_frame(
    frame: P2ProThermalFrame,
    *,
    palette: str = "grayscale",
) -> np.ndarray:
    if frame.normalized_gray_u8 is None:
        raise RuntimeError("No normalized thermal display plane is available.")

    normalized_palette = palette.strip().lower()
    if normalized_palette == "grayscale":
        return frame.normalized_gray_u8
    if normalized_palette == "inferno":
        return cv2.applyColorMap(frame.normalized_gray_u8, cv2.COLORMAP_INFERNO)
    raise ValueError(
        f"Unsupported thermal display palette '{palette}'. Expected grayscale or inferno."
    )


def encode_png_bytes(image: np.ndarray) -> bytes:
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("Could not encode a PNG image from the thermal frame.")
    return encoded.tobytes()


def encode_jpeg_bytes(image: np.ndarray, *, quality: int = 80) -> bytes:
    ok, encoded = cv2.imencode(
        ".jpg",
        image,
        [cv2.IMWRITE_JPEG_QUALITY, quality],
    )
    if not ok:
        raise RuntimeError("Could not encode a JPEG image from the thermal frame.")
    return encoded.tobytes()


def update_observed_fps(
    previous_fps_observed: float | None,
    capture_interval_ms: float | None,
) -> float | None:
    if capture_interval_ms is None or capture_interval_ms <= 0:
        return previous_fps_observed

    instant_fps = 1000.0 / capture_interval_ms
    if previous_fps_observed is None or previous_fps_observed <= 0:
        return instant_fps
    return (previous_fps_observed * 0.8) + (instant_fps * 0.2)
