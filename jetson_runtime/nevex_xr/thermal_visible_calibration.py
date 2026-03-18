from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from math import hypot
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
import urllib.request

import cv2
import numpy as np

from .p2_pro_thermal import RAW_WORD_TO_CELSIUS_OFFSET, RAW_WORD_TO_CELSIUS_SCALE
from .preview_shared_memory_reader import (
    PreviewSharedMemoryFrame,
    PreviewSharedMemoryReader,
    PreviewPublisherRuntimeConfig,
    discover_preview_publisher_runtime,
)

DEFAULT_CALIBRATION_THERMAL_BASE_URL = "http://127.0.0.1:8092"
DEFAULT_CALIBRATION_VISIBLE_EYE = "left"
DEFAULT_CALIBRATION_MATCH_WINDOW_MS = 150.0
DEFAULT_CALIBRATION_SAMPLE_INTERVAL_MS = 100
DEFAULT_CALIBRATION_HISTORY_SIZE = 120
DEFAULT_VISIBLE_SOURCE_DISCOVERY_INTERVAL_MS = 1000
DEFAULT_THERMAL_THRESHOLD_DELTA_C = 1.5
DEFAULT_THERMAL_MIN_BLOB_AREA_PX = 9
DEFAULT_VISIBLE_MIN_MOTION_AREA_PX = 100
DEFAULT_TRANSFORM_MIN_MATCH_COUNT = 6


@dataclass(frozen=True)
class ThermalTargetDetection:
    source_session_id: str
    frame_index: int
    timestamp_ms: int
    monotonic_timestamp_ns: int
    centroid_x: float
    centroid_y: float
    image_width: int
    image_height: int
    blob_area_px: int
    max_word: int
    max_celsius: float
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class VisibleTargetDetection:
    source_session_id: str
    publisher_pid: int
    eye: str
    frame_id: int
    timestamp_ms: int
    monotonic_timestamp_ns: int
    monotonic_timestamp_source: str
    centroid_x: float
    centroid_y: float
    image_width: int
    image_height: int
    blob_area_px: int
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class MatchedCalibrationSample:
    thermal_source_session_id: str
    thermal_frame_index: int
    visible_source_session_id: str
    visible_frame_id: int
    thermal_monotonic_timestamp_ns: int
    visible_monotonic_timestamp_ns: int
    time_delta_ms: float
    thermal_centroid_x: float
    thermal_centroid_y: float
    visible_centroid_x: float
    visible_centroid_y: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CalibrationTransformEstimate:
    model: str
    computed_at_monotonic_ns: int
    matched_sample_count: int
    offset_x: float
    offset_y: float
    scale: float
    confidence: float
    residual_rmse_px: float
    thermal_spread_px: float
    visible_spread_px: float
    match_window_ms: float
    visible_eye: str
    service_session_id: str
    thermal_source_session_id: str | None
    visible_source_session_id: str | None
    visible_monotonic_timestamp_source: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ThermalVisibleCalibrationState:
    def __init__(self, *, service_session_id: str, visible_eye: str, match_window_ms: float) -> None:
        self.lock = threading.Lock()
        self.service_session_id = service_session_id
        self.visible_eye = visible_eye
        self.match_window_ms = match_window_ms
        self.latest_thermal_detection: ThermalTargetDetection | None = None
        self.latest_visible_detection: VisibleTargetDetection | None = None
        self.latest_transform_estimate: CalibrationTransformEstimate | None = None
        self.thermal_source_session_id: str | None = None
        self.visible_source_session_id: str | None = None
        self.visible_source_state = "waiting_for_preview_publisher"
        self.visible_source_note = "Visible preview publisher shared-memory source not discovered yet."
        self.thermal_source_state = "waiting_for_thermal_frame"
        self.thermal_source_note = "Waiting for thermal raw frames."
        self.last_error: str | None = None
        self.updated_at_ms = int(time.time() * 1000)
        self.matched_samples = deque(maxlen=DEFAULT_CALIBRATION_HISTORY_SIZE)
        self.thermal_detections = deque(maxlen=DEFAULT_CALIBRATION_HISTORY_SIZE)
        self.visible_detections = deque(maxlen=DEFAULT_CALIBRATION_HISTORY_SIZE)
        self.matched_thermal_keys: set[str] = set()
        self.matched_visible_keys: set[str] = set()

    def update_thermal_detection(self, detection: ThermalTargetDetection) -> None:
        with self.lock:
            self.latest_thermal_detection = detection
            self.thermal_source_session_id = detection.source_session_id
            self.thermal_source_state = "live"
            self.thermal_source_note = "Thermal centroid detection live."
            self.thermal_detections.append(detection)
            self.updated_at_ms = int(time.time() * 1000)
            self._match_detection_locked()
            self._update_transform_locked()

    def update_visible_detection(self, detection: VisibleTargetDetection) -> None:
        with self.lock:
            self.latest_visible_detection = detection
            self.visible_source_session_id = detection.source_session_id
            self.visible_source_state = "live"
            self.visible_source_note = "Visible centroid detection live."
            self.visible_detections.append(detection)
            self.updated_at_ms = int(time.time() * 1000)
            self._match_detection_locked()
            self._update_transform_locked()

    def update_visible_source_live(
        self,
        *,
        source_session_id: str | None,
        note: str,
    ) -> None:
        with self.lock:
            self.visible_source_state = "live"
            self.visible_source_note = note
            if source_session_id:
                self.visible_source_session_id = source_session_id
            self.updated_at_ms = int(time.time() * 1000)

    def update_visible_source_waiting(self, note: str) -> None:
        with self.lock:
            self.visible_source_state = "waiting_for_preview_publisher"
            self.visible_source_note = note
            self.updated_at_ms = int(time.time() * 1000)

    def update_thermal_source_waiting(self, note: str) -> None:
        with self.lock:
            self.thermal_source_state = "waiting_for_thermal_frame"
            self.thermal_source_note = note
            self.updated_at_ms = int(time.time() * 1000)

    def update_error(self, message: str) -> None:
        with self.lock:
            self.last_error = message
            self.updated_at_ms = int(time.time() * 1000)

    def clear_error(self) -> None:
        with self.lock:
            self.last_error = None
            self.updated_at_ms = int(time.time() * 1000)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "serviceSessionId": self.service_session_id,
                "updatedAtMs": self.updated_at_ms,
                "visibleEye": self.visible_eye,
                "matchWindowMs": self.match_window_ms,
                "thermalSourceState": self.thermal_source_state,
                "thermalSourceNote": self.thermal_source_note,
                "visibleSourceState": self.visible_source_state,
                "visibleSourceNote": self.visible_source_note,
                "lastError": self.last_error,
                "latestThermalDetection": self.latest_thermal_detection.to_dict()
                if self.latest_thermal_detection is not None
                else None,
                "latestVisibleDetection": self.latest_visible_detection.to_dict()
                if self.latest_visible_detection is not None
                else None,
                "latestTransformEstimate": self.latest_transform_estimate.to_dict()
                if self.latest_transform_estimate is not None
                else None,
                "matchedSampleCount": len(self.matched_samples),
                "recentMatchedSamples": [sample.to_dict() for sample in list(self.matched_samples)[-10:]],
                "thermalDetectionCount": len(self.thermal_detections),
                "visibleDetectionCount": len(self.visible_detections),
                "thermalSourceSessionId": self.thermal_source_session_id,
                "visibleSourceSessionId": self.visible_source_session_id,
            }

    def _match_detection_locked(self) -> None:
        thermal_candidates = list(self.thermal_detections)
        visible_candidates = list(self.visible_detections)
        if not thermal_candidates or not visible_candidates:
            return

        latest_thermal = thermal_candidates[-1]
        if self._thermal_key(latest_thermal) not in self.matched_thermal_keys:
            visible_match = self._find_best_visible_match_locked(latest_thermal)
            if visible_match is not None:
                self._record_match_locked(latest_thermal, visible_match)

        latest_visible = visible_candidates[-1]
        if self._visible_key(latest_visible) not in self.matched_visible_keys:
            thermal_match = self._find_best_thermal_match_locked(latest_visible)
            if thermal_match is not None:
                self._record_match_locked(thermal_match, latest_visible)

    def _find_best_visible_match_locked(
        self,
        thermal_detection: ThermalTargetDetection,
    ) -> VisibleTargetDetection | None:
        best_match: VisibleTargetDetection | None = None
        best_delta_ms: float | None = None
        for visible_detection in self.visible_detections:
            if self._visible_key(visible_detection) in self.matched_visible_keys:
                continue
            delta_ms = abs(
                thermal_detection.monotonic_timestamp_ns
                - visible_detection.monotonic_timestamp_ns
            ) / 1_000_000.0
            if delta_ms > self.match_window_ms:
                continue
            if best_delta_ms is None or delta_ms < best_delta_ms:
                best_match = visible_detection
                best_delta_ms = delta_ms
        return best_match

    def _find_best_thermal_match_locked(
        self,
        visible_detection: VisibleTargetDetection,
    ) -> ThermalTargetDetection | None:
        best_match: ThermalTargetDetection | None = None
        best_delta_ms: float | None = None
        for thermal_detection in self.thermal_detections:
            if self._thermal_key(thermal_detection) in self.matched_thermal_keys:
                continue
            delta_ms = abs(
                thermal_detection.monotonic_timestamp_ns
                - visible_detection.monotonic_timestamp_ns
            ) / 1_000_000.0
            if delta_ms > self.match_window_ms:
                continue
            if best_delta_ms is None or delta_ms < best_delta_ms:
                best_match = thermal_detection
                best_delta_ms = delta_ms
        return best_match

    def _record_match_locked(
        self,
        thermal_detection: ThermalTargetDetection,
        visible_detection: VisibleTargetDetection,
    ) -> None:
        thermal_key = self._thermal_key(thermal_detection)
        visible_key = self._visible_key(visible_detection)
        if thermal_key in self.matched_thermal_keys or visible_key in self.matched_visible_keys:
            return

        match = MatchedCalibrationSample(
            thermal_source_session_id=thermal_detection.source_session_id,
            thermal_frame_index=thermal_detection.frame_index,
            visible_source_session_id=visible_detection.source_session_id,
            visible_frame_id=visible_detection.frame_id,
            thermal_monotonic_timestamp_ns=thermal_detection.monotonic_timestamp_ns,
            visible_monotonic_timestamp_ns=visible_detection.monotonic_timestamp_ns,
            time_delta_ms=round(
                abs(
                    thermal_detection.monotonic_timestamp_ns
                    - visible_detection.monotonic_timestamp_ns
                )
                / 1_000_000.0,
                2,
            ),
            thermal_centroid_x=thermal_detection.centroid_x,
            thermal_centroid_y=thermal_detection.centroid_y,
            visible_centroid_x=visible_detection.centroid_x,
            visible_centroid_y=visible_detection.centroid_y,
        )
        self.matched_samples.append(match)
        self.matched_thermal_keys.add(thermal_key)
        self.matched_visible_keys.add(visible_key)

    def _update_transform_locked(self) -> None:
        if len(self.matched_samples) < DEFAULT_TRANSFORM_MIN_MATCH_COUNT:
            return

        thermal_points = np.array(
            [
                [sample.thermal_centroid_x, sample.thermal_centroid_y]
                for sample in self.matched_samples
            ],
            dtype=np.float64,
        )
        visible_points = np.array(
            [
                [sample.visible_centroid_x, sample.visible_centroid_y]
                for sample in self.matched_samples
            ],
            dtype=np.float64,
        )
        design_matrix_rows: list[list[float]] = []
        observation_values: list[float] = []
        for thermal_point, visible_point in zip(thermal_points, visible_points):
            design_matrix_rows.append([thermal_point[0], 1.0, 0.0])
            observation_values.append(float(visible_point[0]))
            design_matrix_rows.append([thermal_point[1], 0.0, 1.0])
            observation_values.append(float(visible_point[1]))

        design_matrix = np.asarray(design_matrix_rows, dtype=np.float64)
        observations = np.asarray(observation_values, dtype=np.float64)
        solution, _, _, _ = np.linalg.lstsq(design_matrix, observations, rcond=None)
        scale = float(solution[0])
        offset_x = float(solution[1])
        offset_y = float(solution[2])

        predicted_visible_points = np.column_stack(
            (
                (thermal_points[:, 0] * scale) + offset_x,
                (thermal_points[:, 1] * scale) + offset_y,
            )
        )
        residuals = visible_points - predicted_visible_points
        residual_rmse_px = float(
            np.sqrt(np.mean(np.sum(np.square(residuals), axis=1)))
        )
        thermal_spread_px = _compute_point_spread_px(thermal_points)
        visible_spread_px = _compute_point_spread_px(visible_points)
        confidence = _compute_transform_confidence(
            matched_sample_count=len(self.matched_samples),
            thermal_spread_px=thermal_spread_px,
            visible_spread_px=visible_spread_px,
            residual_rmse_px=residual_rmse_px,
        )

        latest_visible_detection = self.latest_visible_detection
        self.latest_transform_estimate = CalibrationTransformEstimate(
            model="isotropic_scale_plus_translation",
            computed_at_monotonic_ns=time.monotonic_ns(),
            matched_sample_count=len(self.matched_samples),
            offset_x=round(offset_x, 3),
            offset_y=round(offset_y, 3),
            scale=round(scale, 6),
            confidence=round(confidence, 3),
            residual_rmse_px=round(residual_rmse_px, 3),
            thermal_spread_px=round(thermal_spread_px, 3),
            visible_spread_px=round(visible_spread_px, 3),
            match_window_ms=self.match_window_ms,
            visible_eye=self.visible_eye,
            service_session_id=self.service_session_id,
            thermal_source_session_id=self.thermal_source_session_id,
            visible_source_session_id=self.visible_source_session_id,
            visible_monotonic_timestamp_source=(
                latest_visible_detection.monotonic_timestamp_source
                if latest_visible_detection is not None
                else "unavailable"
            ),
        )

    @staticmethod
    def _thermal_key(detection: ThermalTargetDetection) -> str:
        return f"{detection.source_session_id}:{detection.frame_index}"

    @staticmethod
    def _visible_key(detection: VisibleTargetDetection) -> str:
        return f"{detection.source_session_id}:{detection.eye}:{detection.frame_id}"


class ThermalCalibrationClient:
    def __init__(self, *, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.last_seen_source_session_id: str | None = None
        self.last_seen_frame_index: int | None = None

    def read_latest_detection(self) -> ThermalTargetDetection | None:
        response = urllib.request.urlopen(
            f"{self.base_url}/thermal_raw/latest.bin",
            timeout=2.0,
        )
        try:
            raw_headers = response.headers
            raw_bytes = response.read()
        finally:
            response.close()

        source_session_id = raw_headers.get("X-Thermal-Service-Session-Id")
        frame_index = _parse_required_int_header(raw_headers, "X-Thermal-Frame-Index")
        timestamp_ms = _parse_required_int_header(raw_headers, "X-Thermal-Timestamp-Ms")
        monotonic_timestamp_ns = _parse_required_int_header(
            raw_headers,
            "X-Thermal-Monotonic-Ns",
        )
        raw_width = _parse_required_int_header(raw_headers, "X-Thermal-Raw-Width")
        raw_height = _parse_required_int_header(raw_headers, "X-Thermal-Raw-Height")
        if source_session_id is None:
            raise RuntimeError("Thermal raw endpoint is missing X-Thermal-Service-Session-Id.")
        if (
            source_session_id == self.last_seen_source_session_id
            and frame_index == self.last_seen_frame_index
        ):
            return None

        raw_words = np.frombuffer(raw_bytes, dtype="<u2")
        expected_word_count = raw_width * raw_height
        if raw_words.size != expected_word_count:
            raise RuntimeError(
                "Thermal raw endpoint returned an unexpected payload size."
            )
        raw_words = raw_words.reshape((raw_height, raw_width))
        detection = detect_hot_target_from_raw_words(
            raw_words,
            source_session_id=source_session_id,
            frame_index=frame_index,
            timestamp_ms=timestamp_ms,
            monotonic_timestamp_ns=monotonic_timestamp_ns,
        )
        if detection is not None:
            self.last_seen_source_session_id = source_session_id
            self.last_seen_frame_index = frame_index
        return detection


class VisibleCalibrationClient:
    def __init__(self, *, eye: str) -> None:
        self.eye = eye
        self.shared_memory_reader = PreviewSharedMemoryReader()
        self.last_source_discovery_at_ms = 0
        self.latest_runtime_config: PreviewPublisherRuntimeConfig | None = None
        self.previous_gray_small: np.ndarray | None = None

    def close(self) -> None:
        self.shared_memory_reader.close()

    def read_latest_detection(self) -> VisibleTargetDetection | None:
        self._refresh_runtime_config_if_needed()
        frame = self.shared_memory_reader.read_latest_frame(eye=self.eye)
        if frame is None:
            return None
        return detect_visible_target_from_preview_frame(
            frame,
            previous_gray_small=self.previous_gray_small,
        )

    def update_previous_gray_small(self, gray_small: np.ndarray | None) -> None:
        self.previous_gray_small = gray_small

    def _refresh_runtime_config_if_needed(self) -> None:
        now_ms = int(time.time() * 1000)
        if (
            self.latest_runtime_config is not None
            and now_ms - self.last_source_discovery_at_ms
            < DEFAULT_VISIBLE_SOURCE_DISCOVERY_INTERVAL_MS
        ):
            return
        self.latest_runtime_config = discover_preview_publisher_runtime()
        self.last_source_discovery_at_ms = now_ms
        self.shared_memory_reader.update_runtime_config(self.latest_runtime_config)

    @property
    def source_state(self) -> tuple[str, str]:
        if self.latest_runtime_config is None:
            return (
                "waiting_for_preview_publisher",
                "Visible preview publisher shared-memory source not discovered.",
            )
        return (
            "live",
            (
                "Visible preview publisher shared-memory source discovered: "
                f"{self.latest_runtime_config.shared_memory_path}"
            ),
        )


def detect_hot_target_from_raw_words(
    raw_words: np.ndarray,
    *,
    source_session_id: str,
    frame_index: int,
    timestamp_ms: int,
    monotonic_timestamp_ns: int,
) -> ThermalTargetDetection | None:
    if raw_words.ndim != 2:
        return None

    raw_words_f32 = raw_words.astype(np.float32)
    blurred_words = cv2.GaussianBlur(raw_words_f32, (9, 9), 0)
    max_word = float(blurred_words.max())
    percentile_word = float(np.percentile(blurred_words, 99.5))
    threshold_word = max(
        percentile_word,
        max_word - (DEFAULT_THERMAL_THRESHOLD_DELTA_C * RAW_WORD_TO_CELSIUS_SCALE),
    )
    hot_mask = (blurred_words >= threshold_word).astype(np.uint8)
    hot_mask = cv2.morphologyEx(hot_mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    hot_mask = cv2.dilate(hot_mask, np.ones((3, 3), np.uint8), iterations=1)

    component_count, labels, stats, _ = cv2.connectedComponentsWithStats(hot_mask, 8)
    if component_count <= 1:
        return None

    hottest_y, hottest_x = np.unravel_index(int(np.argmax(blurred_words)), blurred_words.shape)
    selected_label = int(labels[hottest_y, hottest_x])
    if selected_label == 0:
        selected_label = _resolve_largest_component_label(
            stats,
            minimum_area_px=DEFAULT_THERMAL_MIN_BLOB_AREA_PX,
        )
    if selected_label <= 0:
        return None

    component_mask = labels == selected_label
    blob_area_px = int(np.count_nonzero(component_mask))
    if blob_area_px < DEFAULT_THERMAL_MIN_BLOB_AREA_PX:
        return None

    weights = blurred_words * component_mask.astype(np.float32)
    moments = cv2.moments(weights)
    if moments["m00"] <= 0:
        return None

    centroid_x = float(moments["m10"] / moments["m00"])
    centroid_y = float(moments["m01"] / moments["m00"])
    min_word = float(np.median(raw_words_f32))
    max_celsius = (max_word / RAW_WORD_TO_CELSIUS_SCALE) - RAW_WORD_TO_CELSIUS_OFFSET
    confidence = _clamp_confidence(
        min(
            1.0,
            ((max_word - min_word) / 256.0) * min(1.0, blob_area_px / 150.0),
        )
    )

    return ThermalTargetDetection(
        source_session_id=source_session_id,
        frame_index=frame_index,
        timestamp_ms=timestamp_ms,
        monotonic_timestamp_ns=monotonic_timestamp_ns,
        centroid_x=round(centroid_x, 3),
        centroid_y=round(centroid_y, 3),
        image_width=int(raw_words.shape[1]),
        image_height=int(raw_words.shape[0]),
        blob_area_px=blob_area_px,
        max_word=int(round(max_word)),
        max_celsius=round(max_celsius, 3),
        confidence=round(confidence, 3),
    )


def detect_visible_target_from_preview_frame(
    frame: PreviewSharedMemoryFrame,
    *,
    previous_gray_small: np.ndarray | None,
) -> VisibleTargetDetection | None:
    gray = cv2.cvtColor(frame.image_bgr, cv2.COLOR_BGR2GRAY)
    resize_scale = 0.5 if gray.shape[1] >= 640 else 1.0
    if resize_scale != 1.0:
        gray_small = cv2.resize(
            gray,
            (
                int(gray.shape[1] * resize_scale),
                int(gray.shape[0] * resize_scale),
            ),
            interpolation=cv2.INTER_AREA,
        )
    else:
        gray_small = gray

    gray_small = cv2.GaussianBlur(gray_small, (7, 7), 0)
    if previous_gray_small is None or previous_gray_small.shape != gray_small.shape:
        return None

    delta = cv2.absdiff(gray_small, previous_gray_small)
    _, motion_mask = cv2.threshold(delta, 20, 255, cv2.THRESH_BINARY)
    motion_mask = cv2.morphologyEx(
        motion_mask,
        cv2.MORPH_OPEN,
        np.ones((3, 3), np.uint8),
    )
    motion_mask = cv2.dilate(motion_mask, np.ones((5, 5), np.uint8), iterations=1)

    component_count, labels, stats, _ = cv2.connectedComponentsWithStats(motion_mask, 8)
    if component_count <= 1:
        return None

    selected_label = _resolve_largest_component_label(
        stats,
        minimum_area_px=DEFAULT_VISIBLE_MIN_MOTION_AREA_PX,
    )
    if selected_label <= 0:
        return None

    component_mask = labels == selected_label
    blob_area_px = int(np.count_nonzero(component_mask))
    if blob_area_px < DEFAULT_VISIBLE_MIN_MOTION_AREA_PX:
        return None

    weights = delta.astype(np.float32) * component_mask.astype(np.float32)
    moments = cv2.moments(weights)
    if moments["m00"] <= 0:
        return None

    centroid_x_small = float(moments["m10"] / moments["m00"])
    centroid_y_small = float(moments["m01"] / moments["m00"])
    centroid_x = centroid_x_small / resize_scale
    centroid_y = centroid_y_small / resize_scale
    confidence = _clamp_confidence(
        min(
            1.0,
            (float(delta.max()) / 255.0) * min(1.0, blob_area_px / 1200.0),
        )
    )
    return VisibleTargetDetection(
        source_session_id=frame.source_session_id,
        publisher_pid=frame.publisher_pid,
        eye=frame.eye,
        frame_id=frame.frame_id,
        timestamp_ms=frame.timestamp_ms,
        monotonic_timestamp_ns=frame.monotonic_timestamp_ns,
        monotonic_timestamp_source="estimated_from_preview_timestamp_ms",
        centroid_x=round(centroid_x, 3),
        centroid_y=round(centroid_y, 3),
        image_width=frame.image_width,
        image_height=frame.image_height,
        blob_area_px=blob_area_px,
        confidence=round(confidence, 3),
    )


def build_calibration_health_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    transform = snapshot.get("latestTransformEstimate")
    ready = transform is not None and transform.get("confidence", 0) > 0
    return {
        "ok": snapshot.get("lastError") is None,
        "ready": ready,
        "healthState": _resolve_calibration_health_state(snapshot),
        "updatedAtMs": snapshot.get("updatedAtMs"),
        "serviceSessionId": snapshot.get("serviceSessionId"),
        "thermalSourceState": snapshot.get("thermalSourceState"),
        "visibleSourceState": snapshot.get("visibleSourceState"),
        "matchedSampleCount": snapshot.get("matchedSampleCount"),
        "lastError": snapshot.get("lastError"),
    }


def build_calibration_status_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": snapshot.get("lastError") is None,
        "healthState": _resolve_calibration_health_state(snapshot),
        "serviceSessionId": snapshot.get("serviceSessionId"),
        "updatedAtMs": snapshot.get("updatedAtMs"),
        "visibleEye": snapshot.get("visibleEye"),
        "matchWindowMs": snapshot.get("matchWindowMs"),
        "thermalSource": {
            "state": snapshot.get("thermalSourceState"),
            "note": snapshot.get("thermalSourceNote"),
            "sourceSessionId": snapshot.get("thermalSourceSessionId"),
        },
        "visibleSource": {
            "state": snapshot.get("visibleSourceState"),
            "note": snapshot.get("visibleSourceNote"),
            "sourceSessionId": snapshot.get("visibleSourceSessionId"),
        },
        "lastError": snapshot.get("lastError"),
        "latestThermalDetection": snapshot.get("latestThermalDetection"),
        "latestVisibleDetection": snapshot.get("latestVisibleDetection"),
        "transform": snapshot.get("latestTransformEstimate"),
        "matchedSampleCount": snapshot.get("matchedSampleCount"),
        "recentMatchedSamples": snapshot.get("recentMatchedSamples"),
    }


def build_calibration_meta_payload(
    snapshot: dict[str, Any],
    *,
    thermal_base_url: str,
) -> dict[str, Any]:
    return {
        "ok": True,
        "serviceSessionId": snapshot.get("serviceSessionId"),
        "updatedAtMs": snapshot.get("updatedAtMs"),
        "sources": {
            "thermal": {
                "type": "separate_http_service",
                "baseUrl": thermal_base_url,
                "rawEndpoint": "/thermal_raw/latest.bin",
                "primaryTimestampField": "X-Thermal-Monotonic-Ns",
            },
            "visible": {
                "type": "jetson_preview_shared_memory_discovery",
                "eye": snapshot.get("visibleEye"),
                "runtimeState": snapshot.get("visibleSourceState"),
            },
        },
        "methods": {
            "thermalDetection": "hottest_region_threshold_blob_centroid_from_raw16",
            "visibleDetection": "frame_difference_motion_blob_centroid_from_preview_jpeg",
            "pointMatching": "nearest_neighbor_by_monotonic_time_window",
            "transformModel": "isotropic_scale_plus_translation",
        },
        "outputs": {
            "health": "/healthz",
            "status": "/status.json",
            "result": "/result.json",
            "meta": "/meta.json",
        },
        "resultFields": {
            "offsetX": "visible_x ~= (thermal_x * scale) + offsetX",
            "offsetY": "visible_y ~= (thermal_y * scale) + offsetY",
            "scale": "shared isotropic scale between thermal and visible centroid spaces",
            "confidence": "heuristic confidence derived from match count, centroid spread, and residual error",
        },
    }


def build_calibration_result_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    transform = snapshot.get("latestTransformEstimate")
    return {
        "ok": transform is not None,
        "serviceSessionId": snapshot.get("serviceSessionId"),
        "updatedAtMs": snapshot.get("updatedAtMs"),
        "offsetX": transform.get("offset_x") if transform is not None else None,
        "offsetY": transform.get("offset_y") if transform is not None else None,
        "scale": transform.get("scale") if transform is not None else None,
        "confidence": transform.get("confidence") if transform is not None else None,
        "confidenceMetric": "heuristic_0_to_1",
        "residualRmsePx": transform.get("residual_rmse_px") if transform is not None else None,
        "transformModel": transform.get("model") if transform is not None else None,
        "transform": transform,
        "matchedSampleCount": snapshot.get("matchedSampleCount"),
    }


def _resolve_calibration_health_state(snapshot: dict[str, Any]) -> str:
    if snapshot.get("lastError") is not None:
        return "error"
    if snapshot.get("latestTransformEstimate") is not None:
        return "ready"
    if snapshot.get("visibleSourceState") != "live":
        return "waiting_for_visible_source"
    if snapshot.get("thermalSourceState") != "live":
        return "waiting_for_thermal_source"
    if snapshot.get("matchedSampleCount", 0) > 0:
        return "collecting_matches"
    return "tracking"


def _resolve_largest_component_label(
    stats: np.ndarray,
    *,
    minimum_area_px: int,
) -> int:
    best_label = 0
    best_area = 0
    for label in range(1, int(stats.shape[0])):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if area < minimum_area_px:
            continue
        if area > best_area:
            best_label = label
            best_area = area
    return best_label


def _compute_point_spread_px(points: np.ndarray) -> float:
    if points.shape[0] < 2:
        return 0.0
    center = np.mean(points, axis=0)
    distances = np.sqrt(np.sum(np.square(points - center), axis=1))
    return float(np.sqrt(np.mean(np.square(distances))))


def _compute_transform_confidence(
    *,
    matched_sample_count: int,
    thermal_spread_px: float,
    visible_spread_px: float,
    residual_rmse_px: float,
) -> float:
    sample_factor = min(1.0, matched_sample_count / 16.0)
    spread_factor = min(1.0, min(thermal_spread_px, visible_spread_px) / 24.0)
    residual_factor = max(0.0, 1.0 - (residual_rmse_px / 75.0))
    return _clamp_confidence(sample_factor * spread_factor * residual_factor)


def _parse_required_int_header(headers, header_name: str) -> int:
    raw_value = headers.get(header_name)
    if raw_value is None:
        raise RuntimeError(f"Missing required thermal header: {header_name}")
    try:
        return int(raw_value)
    except ValueError as error:
        raise RuntimeError(f"Invalid integer header {header_name}: {raw_value}") from error


def _clamp_confidence(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def run_calibration_workers(
    *,
    state: ThermalVisibleCalibrationState,
    stop_event: threading.Event,
    thermal_base_url: str,
    visible_eye: str,
    sample_interval_ms: int,
) -> list[threading.Thread]:
    thermal_client = ThermalCalibrationClient(base_url=thermal_base_url)
    visible_client = VisibleCalibrationClient(eye=visible_eye)

    threads = [
        threading.Thread(
            target=_thermal_worker_loop,
            args=(state, thermal_client, stop_event, sample_interval_ms),
            daemon=True,
            name="thermal-calibration-worker",
        ),
        threading.Thread(
            target=_visible_worker_loop,
            args=(state, visible_client, stop_event, sample_interval_ms),
            daemon=True,
            name="visible-calibration-worker",
        ),
    ]
    for thread in threads:
        thread.start()
    return threads


def _thermal_worker_loop(
    state: ThermalVisibleCalibrationState,
    thermal_client: ThermalCalibrationClient,
    stop_event: threading.Event,
    sample_interval_ms: int,
) -> None:
    while not stop_event.is_set():
        try:
            detection = thermal_client.read_latest_detection()
            state.clear_error()
            if detection is not None:
                state.update_thermal_detection(detection)
            else:
                state.update_thermal_source_waiting(
                    "Waiting for a fresh thermal detection frame."
                )
        except (HTTPError, URLError, TimeoutError, RuntimeError) as error:
            state.update_error(f"Thermal calibration source error: {error}")
            state.update_thermal_source_waiting(
                "Thermal source unavailable or waiting for a valid raw frame."
            )
        stop_event.wait(sample_interval_ms / 1000.0)


def _visible_worker_loop(
    state: ThermalVisibleCalibrationState,
    visible_client: VisibleCalibrationClient,
    stop_event: threading.Event,
    sample_interval_ms: int,
) -> None:
    while not stop_event.is_set():
        try:
            visible_client._refresh_runtime_config_if_needed()  # noqa: SLF001
            source_state, source_note = visible_client.source_state
            if source_state != "live":
                state.update_visible_source_waiting(source_note)
                stop_event.wait(sample_interval_ms / 1000.0)
                continue

            state.update_visible_source_live(
                source_session_id=(
                    visible_client.latest_runtime_config.source_session_id
                    if visible_client.latest_runtime_config is not None
                    else None
                ),
                note="Visible preview publisher shared-memory source discovered; waiting for a fresh preview frame or motion centroid.",
            )
            frame = visible_client.shared_memory_reader.read_latest_frame(eye=visible_client.eye)
            if frame is None:
                stop_event.wait(sample_interval_ms / 1000.0)
                continue
            gray = cv2.cvtColor(frame.image_bgr, cv2.COLOR_BGR2GRAY)
            resize_scale = 0.5 if gray.shape[1] >= 640 else 1.0
            if resize_scale != 1.0:
                gray_small = cv2.resize(
                    gray,
                    (
                        int(gray.shape[1] * resize_scale),
                        int(gray.shape[0] * resize_scale),
                    ),
                    interpolation=cv2.INTER_AREA,
                )
            else:
                gray_small = gray
            gray_small = cv2.GaussianBlur(gray_small, (7, 7), 0)
            detection = detect_visible_target_from_preview_frame(
                frame,
                previous_gray_small=visible_client.previous_gray_small,
            )
            visible_client.update_previous_gray_small(gray_small)
            state.clear_error()
            if detection is not None:
                state.update_visible_detection(detection)
        except RuntimeError as error:
            state.update_error(f"Visible calibration source error: {error}")
            state.update_visible_source_waiting(
                "Visible preview source unavailable or waiting for motion."
            )
        stop_event.wait(sample_interval_ms / 1000.0)
