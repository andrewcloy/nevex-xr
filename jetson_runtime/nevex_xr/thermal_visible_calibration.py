from __future__ import annotations

from collections import Counter, deque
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
DEFAULT_OVERLAP_DIAGNOSTIC_LOOKBACK_MS = 10_000.0
DEFAULT_OVERLAP_DIAGNOSTIC_MAX_TIME_DELTA_MS = 250.0
DEFAULT_OVERLAP_DIAGNOSTIC_MIN_PAIR_COUNT = 4
DEFAULT_OVERLAP_CENTRAL_REGION_MIN_NORMALIZED = 0.20
DEFAULT_OVERLAP_CENTRAL_REGION_MAX_NORMALIZED = 0.80
DEFAULT_OVERLAP_EDGE_MARGIN_NORMALIZED = 0.12
DEFAULT_ORIENTATION_DIAGNOSTIC_LOOKBACK_MS = 12_000.0
DEFAULT_ORIENTATION_DIAGNOSTIC_MAX_TIME_DELTA_MS = 250.0
DEFAULT_ORIENTATION_DIAGNOSTIC_MIN_PAIR_COUNT = 4
DEFAULT_ORIENTATION_MIN_THERMAL_CONFIDENCE = 0.05
DEFAULT_ORIENTATION_MIN_VISIBLE_CONFIDENCE = 0.02
DEFAULT_ORIENTATION_DOMINANT_MARGIN = 0.04
DEFAULT_ACCEPTED_MATCH_WINDOW_MS = 90.0
DEFAULT_THERMAL_THRESHOLD_DELTA_C = 1.5
DEFAULT_THERMAL_MIN_BLOB_AREA_PX = 9
DEFAULT_THERMAL_MAX_BLOB_AREA_RATIO = 0.08
DEFAULT_THERMAL_MIN_CONTRAST_C = 1.0
DEFAULT_THERMAL_MIN_MOTION_DELTA_C = 0.25
DEFAULT_VISIBLE_MIN_MOTION_AREA_PX = 100
DEFAULT_VISIBLE_MAX_BLOB_AREA_RATIO = 0.10
DEFAULT_VISIBLE_MIN_MEAN_DELTA = 10.0
DEFAULT_VISIBLE_MIN_COMPACTNESS = 0.04
DEFAULT_MIN_ACCEPTED_THERMAL_STEP_PX = 2.5
DEFAULT_MIN_ACCEPTED_VISIBLE_STEP_PX = 16.0
DEFAULT_TRANSFORM_MIN_MATCH_COUNT = 6
DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX = 6.0
DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX = 45.0
DEFAULT_SOLVE_MAX_RESIDUAL_RMSE_PX = 140.0
DEFAULT_SOLVE_MIN_SCALE = 0.15
DEFAULT_SOLVE_MAX_SCALE = 8.0
DEFAULT_SOLVE_MAX_OFFSET_FACTOR = 2.5
DEFAULT_RESULT_READY_CONFIDENCE = 0.20
ORIENTATION_HYPOTHESES: tuple[tuple[str, str], ...] = (
    ("as_is", "As captured"),
    ("flip_x", "Horizontal flip"),
    ("flip_y", "Vertical flip"),
    ("rotate_180", "Rotate 180"),
)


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
    area_ratio: float
    bbox_x: int
    bbox_y: int
    bbox_width: int
    bbox_height: int
    max_word: int
    max_celsius: float
    contrast_celsius: float
    motion_delta_celsius: float | None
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
    area_ratio: float
    bbox_x: int
    bbox_y: int
    bbox_width: int
    bbox_height: int
    mean_delta: float
    max_delta: float
    compactness: float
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
    thermal_confidence: float
    visible_confidence: float
    thermal_centroid_x: float
    thermal_centroid_y: float
    visible_centroid_x: float
    visible_centroid_y: float
    thermal_step_from_previous_px: float | None
    visible_step_from_previous_px: float | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CalibrationTransformEstimate:
    model: str
    computed_at_monotonic_ns: int
    matched_sample_count: int
    offset_x: float | None
    offset_y: float | None
    scale: float | None
    confidence: float
    residual_rmse_px: float | None
    thermal_spread_px: float
    visible_spread_px: float
    average_time_delta_ms: float | None
    max_time_delta_ms: float | None
    match_window_ms: float
    visible_eye: str
    service_session_id: str
    thermal_source_session_id: str | None
    visible_source_session_id: str | None
    visible_monotonic_timestamp_source: str
    solve_valid: bool
    published: bool
    result_state: str
    reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class OrientationHypothesisScore:
    hypothesis_id: str
    description: str
    visible_eye: str
    paired_candidate_count: int
    unpaired_thermal_count: int
    unpaired_visible_count: int
    average_time_delta_ms: float | None
    max_time_delta_ms: float | None
    thermal_spread_px: float
    visible_spread_px: float
    offset_x: float | None
    offset_y: float | None
    scale: float | None
    residual_rmse_px: float | None
    confidence: float
    positive_scale: bool | None
    solve_valid: bool
    score: float
    reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ThermalVisibleCalibrationState:
    def __init__(self, *, service_session_id: str, visible_eye: str, match_window_ms: float) -> None:
        self.lock = threading.Lock()
        self.service_session_id = service_session_id
        self.visible_eye = visible_eye
        self.secondary_visible_eye = "right" if visible_eye == "left" else "left"
        self.match_window_ms = match_window_ms
        self.calibration_state = "waiting_for_visible_source"
        self.calibration_state_note = "Visible preview publisher shared-memory source not discovered yet."
        self.latest_thermal_detection: ThermalTargetDetection | None = None
        self.latest_visible_detection: VisibleTargetDetection | None = None
        self.latest_secondary_visible_detection: VisibleTargetDetection | None = None
        self.latest_transform_estimate: CalibrationTransformEstimate | None = None
        self.thermal_source_session_id: str | None = None
        self.visible_source_session_id: str | None = None
        self.last_visible_source_session_id: str | None = None
        self.visible_source_state = "waiting_for_preview_publisher"
        self.visible_source_note = "Visible preview publisher shared-memory source not discovered yet."
        self.thermal_source_state = "waiting_for_thermal_frame"
        self.thermal_source_note = "Waiting for thermal raw frames."
        self.last_error: str | None = None
        self.updated_at_ms = int(time.time() * 1000)
        self.matched_samples = deque(maxlen=DEFAULT_CALIBRATION_HISTORY_SIZE)
        self.thermal_detections = deque(maxlen=DEFAULT_CALIBRATION_HISTORY_SIZE)
        self.visible_detections = deque(maxlen=DEFAULT_CALIBRATION_HISTORY_SIZE)
        self.secondary_visible_detections = deque(maxlen=DEFAULT_CALIBRATION_HISTORY_SIZE)
        self.consumed_thermal_keys: set[str] = set()
        self.consumed_visible_keys: set[str] = set()
        self.rejected_sample_count = 0
        self.rejected_sample_reason_counts: Counter[str] = Counter()
        self.recent_rejected_samples = deque(maxlen=20)
        self.solve_attempt_count = 0
        self.solve_success_count = 0
        self.solve_in_progress = False

    def update_thermal_detection(self, detection: ThermalTargetDetection) -> None:
        with self.lock:
            if (
                self.thermal_source_session_id is not None
                and self.thermal_source_session_id != detection.source_session_id
            ):
                self._reset_matching_history_locked(
                    "Thermal source session changed; collecting fresh calibration samples."
                )
            self.latest_thermal_detection = detection
            self.thermal_source_session_id = detection.source_session_id
            self.thermal_source_state = "live"
            self.thermal_source_note = "Thermal centroid detection live."
            self.thermal_detections.append(detection)
            self.updated_at_ms = int(time.time() * 1000)
            self._match_detection_locked()
            self._update_transform_locked()
            self._refresh_calibration_state_locked()

    def update_visible_detection(self, detection: VisibleTargetDetection) -> None:
        with self.lock:
            previous_visible_session_id = (
                self.visible_source_session_id or self.last_visible_source_session_id
            )
            if (
                previous_visible_session_id is not None
                and previous_visible_session_id != detection.source_session_id
            ):
                self._reset_matching_history_locked(
                    "Visible preview session changed; collecting fresh calibration samples."
                )
            self.latest_visible_detection = detection
            self.visible_source_session_id = detection.source_session_id
            self.last_visible_source_session_id = detection.source_session_id
            self.visible_source_state = "live"
            self.visible_source_note = "Visible centroid detection live."
            self.visible_detections.append(detection)
            self.updated_at_ms = int(time.time() * 1000)
            self._match_detection_locked()
            self._update_transform_locked()
            self._refresh_calibration_state_locked()

    def update_secondary_visible_detection(self, detection: VisibleTargetDetection) -> None:
        with self.lock:
            previous_visible_session_id = (
                self.visible_source_session_id or self.last_visible_source_session_id
            )
            if (
                previous_visible_session_id is not None
                and previous_visible_session_id != detection.source_session_id
            ):
                self._reset_matching_history_locked(
                    "Visible preview session changed; collecting fresh calibration samples."
                )
            self.latest_secondary_visible_detection = detection
            self.last_visible_source_session_id = detection.source_session_id
            self.secondary_visible_detections.append(detection)
            self.updated_at_ms = int(time.time() * 1000)

    def update_visible_source_live(
        self,
        *,
        source_session_id: str | None,
        note: str,
    ) -> None:
        with self.lock:
            previous_visible_session_id = (
                self.visible_source_session_id or self.last_visible_source_session_id
            )
            if (
                source_session_id is not None
                and previous_visible_session_id is not None
                and previous_visible_session_id != source_session_id
            ):
                self._reset_matching_history_locked(
                    "Visible preview session changed; collecting fresh calibration samples."
                )
            self.visible_source_state = "live"
            self.visible_source_note = note
            if source_session_id:
                self.visible_source_session_id = source_session_id
                self.last_visible_source_session_id = source_session_id
            self.updated_at_ms = int(time.time() * 1000)
            self._refresh_calibration_state_locked()

    def update_visible_source_waiting(self, note: str) -> None:
        with self.lock:
            self.visible_source_state = "waiting_for_preview_publisher"
            self.visible_source_note = note
            self.visible_source_session_id = None
            self.latest_visible_detection = None
            self.latest_secondary_visible_detection = None
            self.updated_at_ms = int(time.time() * 1000)
            self._refresh_calibration_state_locked()

    def update_thermal_source_live(
        self,
        *,
        source_session_id: str | None,
        note: str,
    ) -> None:
        with self.lock:
            self.thermal_source_state = "live"
            self.thermal_source_note = note
            if source_session_id:
                self.thermal_source_session_id = source_session_id
            self.updated_at_ms = int(time.time() * 1000)
            self._refresh_calibration_state_locked()

    def update_thermal_source_waiting(self, note: str) -> None:
        with self.lock:
            self.thermal_source_state = "waiting_for_thermal_frame"
            self.thermal_source_note = note
            self.thermal_source_session_id = None
            self.updated_at_ms = int(time.time() * 1000)
            self._refresh_calibration_state_locked()

    def update_error(self, message: str) -> None:
        with self.lock:
            self.last_error = message
            self.updated_at_ms = int(time.time() * 1000)
            self._refresh_calibration_state_locked()

    def clear_error(self) -> None:
        with self.lock:
            self.last_error = None
            self.updated_at_ms = int(time.time() * 1000)
            self._refresh_calibration_state_locked()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            sample_quality = self._build_sample_quality_summary_locked()
            overlap_readiness = self._build_overlap_readiness_locked()
            orientation_diagnostic = self._build_orientation_diagnostic_locked()
            return {
                "serviceSessionId": self.service_session_id,
                "updatedAtMs": self.updated_at_ms,
                "visibleEye": self.visible_eye,
                "secondaryVisibleEye": self.secondary_visible_eye,
                "matchWindowMs": self.match_window_ms,
                "calibrationState": self.calibration_state,
                "calibrationStateNote": self.calibration_state_note,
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
                "rejectedSampleCount": self.rejected_sample_count,
                "rejectedSamplesByReason": dict(self.rejected_sample_reason_counts),
                "recentRejectedSamples": list(self.recent_rejected_samples)[-10:],
                "solveAttemptCount": self.solve_attempt_count,
                "solveSuccessCount": self.solve_success_count,
                "sampleQuality": sample_quality,
                "overlapReadinessState": overlap_readiness.get("state"),
                "overlapReadiness": overlap_readiness,
                "orientationDiagnostic": orientation_diagnostic,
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
        if self._thermal_key(latest_thermal) not in self.consumed_thermal_keys:
            visible_match = self._find_best_visible_match_locked(latest_thermal)
            if visible_match is not None:
                self._record_match_locked(latest_thermal, visible_match)

        latest_visible = visible_candidates[-1]
        if self._visible_key(latest_visible) not in self.consumed_visible_keys:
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
            if self._visible_key(visible_detection) in self.consumed_visible_keys:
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
            if self._thermal_key(thermal_detection) in self.consumed_thermal_keys:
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
        if thermal_key in self.consumed_thermal_keys or visible_key in self.consumed_visible_keys:
            return

        time_delta_ms = round(
            abs(
                thermal_detection.monotonic_timestamp_ns
                - visible_detection.monotonic_timestamp_ns
            )
            / 1_000_000.0,
            2,
        )
        previous_sample = self.matched_samples[-1] if self.matched_samples else None
        thermal_step_px = (
            hypot(
                thermal_detection.centroid_x - previous_sample.thermal_centroid_x,
                thermal_detection.centroid_y - previous_sample.thermal_centroid_y,
            )
            if previous_sample is not None
            else None
        )
        visible_step_px = (
            hypot(
                visible_detection.centroid_x - previous_sample.visible_centroid_x,
                visible_detection.centroid_y - previous_sample.visible_centroid_y,
            )
            if previous_sample is not None
            else None
        )
        match = MatchedCalibrationSample(
            thermal_source_session_id=thermal_detection.source_session_id,
            thermal_frame_index=thermal_detection.frame_index,
            visible_source_session_id=visible_detection.source_session_id,
            visible_frame_id=visible_detection.frame_id,
            thermal_monotonic_timestamp_ns=thermal_detection.monotonic_timestamp_ns,
            visible_monotonic_timestamp_ns=visible_detection.monotonic_timestamp_ns,
            time_delta_ms=time_delta_ms,
            thermal_confidence=thermal_detection.confidence,
            visible_confidence=visible_detection.confidence,
            thermal_centroid_x=thermal_detection.centroid_x,
            thermal_centroid_y=thermal_detection.centroid_y,
            visible_centroid_x=visible_detection.centroid_x,
            visible_centroid_y=visible_detection.centroid_y,
            thermal_step_from_previous_px=(
                round(thermal_step_px, 3) if thermal_step_px is not None else None
            ),
            visible_step_from_previous_px=(
                round(visible_step_px, 3) if visible_step_px is not None else None
            ),
        )
        self.consumed_thermal_keys.add(thermal_key)
        self.consumed_visible_keys.add(visible_key)

        accepted, reason = self._accept_candidate_match_locked(
            thermal_detection=thermal_detection,
            visible_detection=visible_detection,
            candidate=match,
        )
        if not accepted:
            self._record_rejected_sample_locked(
                reason=reason or "rejected",
                candidate=match,
            )
            return

        self.matched_samples.append(match)

    def _update_transform_locked(self) -> None:
        if len(self.matched_samples) < DEFAULT_TRANSFORM_MIN_MATCH_COUNT:
            self.solve_in_progress = False
            return

        self.solve_in_progress = True
        self.solve_attempt_count += 1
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
        thermal_spread_px = _compute_point_spread_px(thermal_points)
        visible_spread_px = _compute_point_spread_px(visible_points)
        average_time_delta_ms = float(
            np.mean([sample.time_delta_ms for sample in self.matched_samples])
        )
        max_time_delta_ms = float(
            max(sample.time_delta_ms for sample in self.matched_samples)
        )
        latest_visible_detection = self.latest_visible_detection

        if thermal_spread_px < DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX:
            self.latest_transform_estimate = CalibrationTransformEstimate(
                model="isotropic_scale_plus_translation",
                computed_at_monotonic_ns=time.monotonic_ns(),
                matched_sample_count=len(self.matched_samples),
                offset_x=None,
                offset_y=None,
                scale=None,
                confidence=0.0,
                residual_rmse_px=None,
                thermal_spread_px=round(thermal_spread_px, 3),
                visible_spread_px=round(visible_spread_px, 3),
                average_time_delta_ms=round(average_time_delta_ms, 2),
                max_time_delta_ms=round(max_time_delta_ms, 2),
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
                solve_valid=False,
                published=False,
                result_state="low_confidence",
                reason="thermal_spread_too_small",
            )
            self.solve_in_progress = False
            return
        if visible_spread_px < DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX:
            self.latest_transform_estimate = CalibrationTransformEstimate(
                model="isotropic_scale_plus_translation",
                computed_at_monotonic_ns=time.monotonic_ns(),
                matched_sample_count=len(self.matched_samples),
                offset_x=None,
                offset_y=None,
                scale=None,
                confidence=0.0,
                residual_rmse_px=None,
                thermal_spread_px=round(thermal_spread_px, 3),
                visible_spread_px=round(visible_spread_px, 3),
                average_time_delta_ms=round(average_time_delta_ms, 2),
                max_time_delta_ms=round(max_time_delta_ms, 2),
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
                solve_valid=False,
                published=False,
                result_state="low_confidence",
                reason="visible_spread_too_small",
            )
            self.solve_in_progress = False
            return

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
        confidence = _compute_transform_confidence(
            matched_sample_count=len(self.matched_samples),
            thermal_spread_px=thermal_spread_px,
            visible_spread_px=visible_spread_px,
            residual_rmse_px=residual_rmse_px,
            average_time_delta_ms=average_time_delta_ms,
        )
        solve_rejection_reason = _validate_transform_solution(
            scale=scale,
            offset_x=offset_x,
            offset_y=offset_y,
            residual_rmse_px=residual_rmse_px,
            visible_width=(
                latest_visible_detection.image_width
                if latest_visible_detection is not None
                else None
            ),
            visible_height=(
                latest_visible_detection.image_height
                if latest_visible_detection is not None
                else None
            ),
        )
        published = solve_rejection_reason is None
        result_state = (
            "result_ready"
            if published and confidence >= DEFAULT_RESULT_READY_CONFIDENCE
            else "low_confidence"
        )
        reason = (
            solve_rejection_reason
            if solve_rejection_reason is not None
            else (
                None
                if result_state == "result_ready"
                else "confidence_below_ready_threshold"
            )
        )
        self.latest_transform_estimate = CalibrationTransformEstimate(
            model="isotropic_scale_plus_translation",
            computed_at_monotonic_ns=time.monotonic_ns(),
            matched_sample_count=len(self.matched_samples),
            offset_x=round(offset_x, 3) if published else None,
            offset_y=round(offset_y, 3) if published else None,
            scale=round(scale, 6) if published else None,
            confidence=round(confidence, 3),
            residual_rmse_px=round(residual_rmse_px, 3),
            thermal_spread_px=round(thermal_spread_px, 3),
            visible_spread_px=round(visible_spread_px, 3),
            average_time_delta_ms=round(average_time_delta_ms, 2),
            max_time_delta_ms=round(max_time_delta_ms, 2),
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
            solve_valid=solve_rejection_reason is None,
            published=published,
            result_state=result_state,
            reason=reason,
        )
        if solve_rejection_reason is None:
            self.solve_success_count += 1
        self.solve_in_progress = False

    @staticmethod
    def _thermal_key(detection: ThermalTargetDetection) -> str:
        return f"{detection.source_session_id}:{detection.frame_index}"

    @staticmethod
    def _visible_key(detection: VisibleTargetDetection) -> str:
        return f"{detection.source_session_id}:{detection.eye}:{detection.frame_id}"

    def _accept_candidate_match_locked(
        self,
        *,
        thermal_detection: ThermalTargetDetection,
        visible_detection: VisibleTargetDetection,
        candidate: MatchedCalibrationSample,
    ) -> tuple[bool, str | None]:
        if candidate.time_delta_ms > DEFAULT_ACCEPTED_MATCH_WINDOW_MS:
            return False, "time_delta_too_large"
        if thermal_detection.confidence < 0.30:
            return False, "thermal_target_low_confidence"
        if visible_detection.confidence < 0.15:
            return False, "visible_target_low_confidence"
        if thermal_detection.contrast_celsius < DEFAULT_THERMAL_MIN_CONTRAST_C:
            return False, "thermal_target_not_distinct"
        if (
            thermal_detection.motion_delta_celsius is not None
            and thermal_detection.motion_delta_celsius < DEFAULT_THERMAL_MIN_MOTION_DELTA_C
        ):
            return False, "thermal_target_static"
        if thermal_detection.area_ratio > DEFAULT_THERMAL_MAX_BLOB_AREA_RATIO:
            return False, "thermal_target_too_broad"
        if visible_detection.mean_delta < DEFAULT_VISIBLE_MIN_MEAN_DELTA:
            return False, "visible_motion_too_weak"
        if visible_detection.area_ratio > DEFAULT_VISIBLE_MAX_BLOB_AREA_RATIO:
            return False, "visible_motion_too_broad"
        if visible_detection.compactness < DEFAULT_VISIBLE_MIN_COMPACTNESS:
            return False, "visible_motion_too_diffuse"
        if (
            candidate.thermal_step_from_previous_px is not None
            and candidate.thermal_step_from_previous_px < DEFAULT_MIN_ACCEPTED_THERMAL_STEP_PX
        ):
            return False, "insufficient_thermal_motion"
        if (
            candidate.visible_step_from_previous_px is not None
            and candidate.visible_step_from_previous_px < DEFAULT_MIN_ACCEPTED_VISIBLE_STEP_PX
        ):
            return False, "insufficient_visible_motion"
        return True, None

    def _record_rejected_sample_locked(
        self,
        *,
        reason: str,
        candidate: MatchedCalibrationSample,
    ) -> None:
        self.rejected_sample_count += 1
        self.rejected_sample_reason_counts[reason] += 1
        self.recent_rejected_samples.append(
            {
                "reason": reason,
                "timeDeltaMs": candidate.time_delta_ms,
                "thermalFrameIndex": candidate.thermal_frame_index,
                "visibleFrameId": candidate.visible_frame_id,
                "thermalStepPx": candidate.thermal_step_from_previous_px,
                "visibleStepPx": candidate.visible_step_from_previous_px,
            }
        )

    def _reset_matching_history_locked(self, note: str) -> None:
        self.latest_visible_detection = None
        self.latest_secondary_visible_detection = None
        self.latest_transform_estimate = None
        self.matched_samples.clear()
        self.thermal_detections.clear()
        self.visible_detections.clear()
        self.secondary_visible_detections.clear()
        self.consumed_thermal_keys.clear()
        self.consumed_visible_keys.clear()
        self.rejected_sample_count = 0
        self.rejected_sample_reason_counts.clear()
        self.recent_rejected_samples.clear()
        self.solve_attempt_count = 0
        self.solve_success_count = 0
        self.solve_in_progress = False
        self.calibration_state_note = note

    def _build_sample_quality_summary_locked(self) -> dict[str, Any]:
        accepted_samples = list(self.matched_samples)
        if accepted_samples:
            thermal_points = np.asarray(
                [
                    [sample.thermal_centroid_x, sample.thermal_centroid_y]
                    for sample in accepted_samples
                ],
                dtype=np.float64,
            )
            visible_points = np.asarray(
                [
                    [sample.visible_centroid_x, sample.visible_centroid_y]
                    for sample in accepted_samples
                ],
                dtype=np.float64,
            )
            thermal_spread_px = _compute_point_spread_px(thermal_points)
            visible_spread_px = _compute_point_spread_px(visible_points)
            average_time_delta_ms = float(
                np.mean([sample.time_delta_ms for sample in accepted_samples])
            )
            max_time_delta_ms = float(max(sample.time_delta_ms for sample in accepted_samples))
            latest_sample = accepted_samples[-1]
        else:
            thermal_spread_px = 0.0
            visible_spread_px = 0.0
            average_time_delta_ms = 0.0
            max_time_delta_ms = 0.0
            latest_sample = None
        return {
            "acceptedSampleCount": len(accepted_samples),
            "rejectedSampleCount": self.rejected_sample_count,
            "rejectedSamplesByReason": dict(self.rejected_sample_reason_counts),
            "averageAcceptedTimeDeltaMs": (
                round(average_time_delta_ms, 2) if accepted_samples else None
            ),
            "maxAcceptedTimeDeltaMs": (
                round(max_time_delta_ms, 2) if accepted_samples else None
            ),
            "thermalSpreadPx": round(thermal_spread_px, 3),
            "visibleSpreadPx": round(visible_spread_px, 3),
            "minimumRequiredSampleCount": DEFAULT_TRANSFORM_MIN_MATCH_COUNT,
            "minimumThermalSpreadPx": DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX,
            "minimumVisibleSpreadPx": DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX,
            "latestAcceptedThermalStepPx": (
                latest_sample.thermal_step_from_previous_px if latest_sample is not None else None
            ),
            "latestAcceptedVisibleStepPx": (
                latest_sample.visible_step_from_previous_px if latest_sample is not None else None
            ),
        }

    def _build_overlap_readiness_locked(self) -> dict[str, Any]:
        latest_monotonic_ns_candidates = [
            detection.monotonic_timestamp_ns
            for detection in (
                self.latest_thermal_detection,
                self.latest_visible_detection,
            )
            if detection is not None
        ]
        latest_detection_time_delta_ms = (
            round(
                abs(
                    self.latest_thermal_detection.monotonic_timestamp_ns
                    - self.latest_visible_detection.monotonic_timestamp_ns
                )
                / 1_000_000.0,
                2,
            )
            if self.latest_thermal_detection is not None and self.latest_visible_detection is not None
            else None
        )
        max_pair_time_delta_ms = max(
            self.match_window_ms,
            DEFAULT_OVERLAP_DIAGNOSTIC_MAX_TIME_DELTA_MS,
        )
        default_payload = {
            "available": False,
            "state": "overlapUnknown",
            "score": 0.0,
            "physicallyViable": False,
            "configuredVisibleEye": self.visible_eye,
            "lookbackMs": DEFAULT_OVERLAP_DIAGNOSTIC_LOOKBACK_MS,
            "preferredCentralRegionNormalized": {
                "xMin": DEFAULT_OVERLAP_CENTRAL_REGION_MIN_NORMALIZED,
                "xMax": DEFAULT_OVERLAP_CENTRAL_REGION_MAX_NORMALIZED,
                "yMin": DEFAULT_OVERLAP_CENTRAL_REGION_MIN_NORMALIZED,
                "yMax": DEFAULT_OVERLAP_CENTRAL_REGION_MAX_NORMALIZED,
            },
            "latestDetectionsTimeDeltaMs": latest_detection_time_delta_ms,
            "latestDetectionsTimeAligned": (
                latest_detection_time_delta_ms is not None
                and latest_detection_time_delta_ms <= max_pair_time_delta_ms
            ),
            "recentThermalDetectionCount": 0,
            "recentVisibleDetectionCount": 0,
            "thermalCentralDetectionCount": 0,
            "visibleCentralDetectionCount": 0,
            "thermalEdgeDetectionCount": 0,
            "visibleEdgeDetectionCount": 0,
            "timeAlignedPairCount": 0,
            "sharedCentralPairCount": 0,
            "averagePairTimeDeltaMs": None,
            "averageCentralPairTimeDeltaMs": None,
            "thermalMotionSpanPx": 0.0,
            "visibleMotionSpanPx": 0.0,
            "thermalCentralMotionSpanPx": 0.0,
            "visibleCentralMotionSpanPx": 0.0,
            "thermalMovingEnough": False,
            "visibleMovingEnough": False,
            "sharedCentralMotionReady": False,
            "latestThermalInsidePreferredCentralRegion": (
                _is_inside_preferred_central_region(self.latest_thermal_detection)
                if self.latest_thermal_detection is not None
                else None
            ),
            "latestVisibleInsidePreferredCentralRegion": (
                _is_inside_preferred_central_region(self.latest_visible_detection)
                if self.latest_visible_detection is not None
                else None
            ),
            "latestThermalNearEdge": (
                _is_near_image_edge(self.latest_thermal_detection)
                if self.latest_thermal_detection is not None
                else None
            ),
            "latestVisibleNearEdge": (
                _is_near_image_edge(self.latest_visible_detection)
                if self.latest_visible_detection is not None
                else None
            ),
            "blockingFactors": [],
            "recommendedAction": (
                "Stabilize the mounts and move one obvious warm target through the middle "
                "of both views before expecting calibration."
            ),
            "checks": {
                "thermalTargetSeenRecently": False,
                "visibleTargetSeenRecently": False,
                "bothSensorsSeeingTargetsRecently": False,
                "thermalTargetMovingEnough": False,
                "visibleTargetMovingEnough": False,
                "thermalTargetEdgeBiased": False,
                "visibleMotionEdgeBiased": False,
                "hasTimeAlignedPairs": False,
                "hasSharedCentralPairs": False,
                "calibrationPhysicallyViable": False,
            },
            "likelyIssue": "insufficient_recent_motion",
            "note": (
                "Need recent thermal and visible detections before overlap readiness can "
                "be assessed."
            ),
        }
        if not latest_monotonic_ns_candidates:
            return default_payload

        reference_monotonic_ns = max(latest_monotonic_ns_candidates)
        thermal_candidates = _filter_recent_detections_by_time(
            self.thermal_detections,
            reference_monotonic_ns=reference_monotonic_ns,
            lookback_ms=DEFAULT_OVERLAP_DIAGNOSTIC_LOOKBACK_MS,
            minimum_confidence=DEFAULT_ORIENTATION_MIN_THERMAL_CONFIDENCE,
        )
        visible_candidates = _filter_recent_detections_by_time(
            self.visible_detections,
            reference_monotonic_ns=reference_monotonic_ns,
            lookback_ms=DEFAULT_OVERLAP_DIAGNOSTIC_LOOKBACK_MS,
            minimum_confidence=DEFAULT_ORIENTATION_MIN_VISIBLE_CONFIDENCE,
        )

        thermal_region_summary = _build_recent_detection_region_summary(thermal_candidates)
        visible_region_summary = _build_recent_detection_region_summary(visible_candidates)
        thermal_seen_recently = bool(thermal_candidates)
        visible_seen_recently = bool(visible_candidates)
        both_sensors_seeing_targets_recently = (
            thermal_seen_recently and visible_seen_recently
        )
        thermal_edge_biased = bool(
            thermal_seen_recently and thermal_region_summary["edgeRatio"] >= 0.5
        )
        visible_edge_biased = bool(
            visible_seen_recently and visible_region_summary["edgeRatio"] >= 0.5
        )
        payload = {
            **default_payload,
            "available": bool(thermal_candidates or visible_candidates),
            "recentThermalDetectionCount": thermal_region_summary["recentDetectionCount"],
            "recentVisibleDetectionCount": visible_region_summary["recentDetectionCount"],
            "thermalCentralDetectionCount": thermal_region_summary["centralDetectionCount"],
            "visibleCentralDetectionCount": visible_region_summary["centralDetectionCount"],
            "thermalEdgeDetectionCount": thermal_region_summary["edgeDetectionCount"],
            "visibleEdgeDetectionCount": visible_region_summary["edgeDetectionCount"],
            "thermalMotionSpanPx": thermal_region_summary["motionSpanPx"],
            "visibleMotionSpanPx": visible_region_summary["motionSpanPx"],
            "thermalCentralMotionSpanPx": thermal_region_summary["centralMotionSpanPx"],
            "visibleCentralMotionSpanPx": visible_region_summary["centralMotionSpanPx"],
            "checks": {
                **default_payload["checks"],
                "thermalTargetSeenRecently": thermal_seen_recently,
                "visibleTargetSeenRecently": visible_seen_recently,
                "bothSensorsSeeingTargetsRecently": both_sensors_seeing_targets_recently,
                "thermalTargetEdgeBiased": thermal_edge_biased,
                "visibleMotionEdgeBiased": visible_edge_biased,
            },
        }

        candidate_pairs: list[tuple[ThermalTargetDetection, VisibleTargetDetection, float]] = []
        central_pairs: list[tuple[ThermalTargetDetection, VisibleTargetDetection, float]] = []
        average_pair_time_delta_ms: float | None = None
        average_central_pair_time_delta_ms: float | None = None
        thermal_moving_enough = (
            thermal_region_summary["motionSpanPx"] >= DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX
        )
        visible_moving_enough = (
            visible_region_summary["motionSpanPx"] >= DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX
        )
        shared_central_motion_ready = False
        if both_sensors_seeing_targets_recently:
            candidate_pairs, _unpaired_thermal_count, _unpaired_visible_count = (
                _build_orientation_candidate_pairs(
                    thermal_candidates=thermal_candidates,
                    visible_candidates=visible_candidates,
                    max_time_delta_ms=max_pair_time_delta_ms,
                )
            )
            central_pairs = [
                (thermal_detection, visible_detection, delta_ms)
                for thermal_detection, visible_detection, delta_ms in candidate_pairs
                if _is_inside_preferred_central_region(thermal_detection)
                and _is_inside_preferred_central_region(visible_detection)
            ]
            average_pair_time_delta_ms = (
                round(
                    float(np.mean([delta_ms for _thermal, _visible, delta_ms in candidate_pairs])),
                    2,
                )
                if candidate_pairs
                else None
            )
            average_central_pair_time_delta_ms = (
                round(
                    float(np.mean([delta_ms for _thermal, _visible, delta_ms in central_pairs])),
                    2,
                )
                if central_pairs
                else None
            )
            shared_central_motion_ready = bool(
                len(central_pairs) >= DEFAULT_OVERLAP_DIAGNOSTIC_MIN_PAIR_COUNT
                and thermal_region_summary["centralMotionSpanPx"] >= DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX
                and visible_region_summary["centralMotionSpanPx"] >= DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX
                and not thermal_edge_biased
                and not visible_edge_biased
            )

        payload["timeAlignedPairCount"] = len(candidate_pairs)
        payload["sharedCentralPairCount"] = len(central_pairs)
        payload["averagePairTimeDeltaMs"] = average_pair_time_delta_ms
        payload["averageCentralPairTimeDeltaMs"] = average_central_pair_time_delta_ms
        payload["thermalMovingEnough"] = thermal_moving_enough
        payload["visibleMovingEnough"] = visible_moving_enough
        payload["sharedCentralMotionReady"] = shared_central_motion_ready
        payload["checks"].update(
            {
                "thermalTargetMovingEnough": thermal_moving_enough,
                "visibleTargetMovingEnough": visible_moving_enough,
                "hasTimeAlignedPairs": bool(candidate_pairs),
                "hasSharedCentralPairs": bool(central_pairs),
            }
        )

        pair_factor = min(
            1.0,
            len(candidate_pairs) / max(DEFAULT_OVERLAP_DIAGNOSTIC_MIN_PAIR_COUNT, 1),
        )
        central_pair_factor = min(
            1.0,
            len(central_pairs) / max(DEFAULT_OVERLAP_DIAGNOSTIC_MIN_PAIR_COUNT, 1),
        )
        thermal_motion_factor = min(
            1.0,
            thermal_region_summary["centralMotionSpanPx"]
            / max(DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX, 1.0),
        )
        visible_motion_factor = min(
            1.0,
            visible_region_summary["centralMotionSpanPx"]
            / max(DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX, 1.0),
        )
        central_presence_factor = min(
            1.0,
            (
                thermal_region_summary["centralRatio"]
                + visible_region_summary["centralRatio"]
            )
            / 2.0,
        )
        time_factor = (
            max(
                0.0,
                1.0
                - (
                    (average_pair_time_delta_ms or max_pair_time_delta_ms)
                    / max(max_pair_time_delta_ms, 1.0)
                ),
            )
            if candidate_pairs
            else 0.0
        )
        edge_penalty_factor = max(
            0.0,
            1.0
            - max(
                thermal_region_summary["edgeRatio"],
                visible_region_summary["edgeRatio"],
            ),
        )
        payload["score"] = round(
            _clamp_confidence(
                (pair_factor * 0.25)
                + (central_pair_factor * 0.25)
                + (thermal_motion_factor * 0.15)
                + (visible_motion_factor * 0.15)
                + (central_presence_factor * 0.10)
                + (time_factor * 0.05)
                + (edge_penalty_factor * 0.05)
            ),
            3,
        )
        blocking_factors = _build_overlap_blocking_factors(
            thermal_seen_recently=thermal_seen_recently,
            visible_seen_recently=visible_seen_recently,
            thermal_moving_enough=thermal_moving_enough,
            visible_moving_enough=visible_moving_enough,
            thermal_edge_biased=thermal_edge_biased,
            visible_edge_biased=visible_edge_biased,
            time_aligned_pair_count=len(candidate_pairs),
            shared_central_pair_count=len(central_pairs),
        )
        physically_viable = bool(shared_central_motion_ready and not blocking_factors)
        payload["physicallyViable"] = physically_viable
        payload["checks"]["calibrationPhysicallyViable"] = physically_viable
        payload["blockingFactors"] = blocking_factors
        payload["state"] = (
            "overlapLikely"
            if physically_viable
            else (
                "overlapWeak"
                if both_sensors_seeing_targets_recently
                else "overlapUnknown"
            )
        )
        payload["likelyIssue"] = _choose_primary_overlap_issue(
            blocking_factors,
            fallback_issue="shared_central_motion_ready" if physically_viable else "insufficient_recent_motion",
        )
        payload["note"] = _build_overlap_readiness_note(
            physically_viable=physically_viable,
            blocking_factors=blocking_factors,
        )
        payload["recommendedAction"] = _build_overlap_recommended_action(
            physically_viable=physically_viable,
            blocking_factors=blocking_factors,
        )
        return payload

    def _build_orientation_diagnostic_locked(self) -> dict[str, Any]:
        latest_monotonic_ns_candidates = [
            detection.monotonic_timestamp_ns
            for detection in (
                self.latest_thermal_detection,
                self.latest_visible_detection,
                self.latest_secondary_visible_detection,
            )
            if detection is not None
        ]
        if not latest_monotonic_ns_candidates:
            return {
                "available": False,
                "configuredVisibleEye": self.visible_eye,
                "testedVisibleEyes": [],
                "bestHypothesisId": None,
                "bestVisibleEye": None,
                "dominant": False,
                "likelyIssue": "insufficient_recent_motion",
                "note": "Need recent thermal and visible detections to score orientation hypotheses.",
                "hypotheses": [],
            }

        reference_monotonic_ns = max(latest_monotonic_ns_candidates)
        thermal_candidates = _filter_recent_detections_by_time(
            self.thermal_detections,
            reference_monotonic_ns=reference_monotonic_ns,
            lookback_ms=DEFAULT_ORIENTATION_DIAGNOSTIC_LOOKBACK_MS,
            minimum_confidence=DEFAULT_ORIENTATION_MIN_THERMAL_CONFIDENCE,
        )
        visible_histories: list[tuple[str, list[VisibleTargetDetection]]] = []
        visible_candidates = _filter_recent_detections_by_time(
            self.visible_detections,
            reference_monotonic_ns=reference_monotonic_ns,
            lookback_ms=DEFAULT_ORIENTATION_DIAGNOSTIC_LOOKBACK_MS,
            minimum_confidence=DEFAULT_ORIENTATION_MIN_VISIBLE_CONFIDENCE,
        )
        if visible_candidates:
            visible_histories.append((self.visible_eye, visible_candidates))
        secondary_visible_candidates = _filter_recent_detections_by_time(
            self.secondary_visible_detections,
            reference_monotonic_ns=reference_monotonic_ns,
            lookback_ms=DEFAULT_ORIENTATION_DIAGNOSTIC_LOOKBACK_MS,
            minimum_confidence=DEFAULT_ORIENTATION_MIN_VISIBLE_CONFIDENCE,
        )
        if secondary_visible_candidates:
            visible_histories.append((self.secondary_visible_eye, secondary_visible_candidates))

        if not thermal_candidates or not visible_histories:
            return {
                "available": False,
                "configuredVisibleEye": self.visible_eye,
                "testedVisibleEyes": [eye for eye, _detections in visible_histories],
                "bestHypothesisId": None,
                "bestVisibleEye": None,
                "dominant": False,
                "likelyIssue": "insufficient_recent_motion",
                "note": (
                    "Need recent overlapping thermal and visible detections to score "
                    "orientation hypotheses."
                ),
                "hypotheses": [],
            }

        hypotheses: list[OrientationHypothesisScore] = []
        for visible_eye, eye_detections in visible_histories:
            candidate_pairs, unpaired_thermal_count, unpaired_visible_count = (
                _build_orientation_candidate_pairs(
                    thermal_candidates=thermal_candidates,
                    visible_candidates=eye_detections,
                    max_time_delta_ms=max(
                        self.match_window_ms,
                        DEFAULT_ORIENTATION_DIAGNOSTIC_MAX_TIME_DELTA_MS,
                    ),
                )
            )
            for hypothesis_id, description in ORIENTATION_HYPOTHESES:
                hypotheses.append(
                    _score_orientation_hypothesis(
                        hypothesis_id=hypothesis_id,
                        description=description,
                        visible_eye=visible_eye,
                        candidate_pairs=candidate_pairs,
                        unpaired_thermal_count=unpaired_thermal_count,
                        unpaired_visible_count=unpaired_visible_count,
                    )
                )

        hypotheses.sort(
            key=lambda hypothesis: (
                hypothesis.score,
                1 if hypothesis.solve_valid else 0,
                hypothesis.paired_candidate_count,
            ),
            reverse=True,
        )
        best_hypothesis = hypotheses[0] if hypotheses else None
        second_best_hypothesis = hypotheses[1] if len(hypotheses) > 1 else None
        dominant = bool(
            best_hypothesis
            and best_hypothesis.score >= 0.05
            and best_hypothesis.paired_candidate_count >= DEFAULT_ORIENTATION_DIAGNOSTIC_MIN_PAIR_COUNT
            and (
                best_hypothesis.solve_valid
                or bool(best_hypothesis.positive_scale)
            )
            and (
                second_best_hypothesis is None
                or best_hypothesis.score
                >= second_best_hypothesis.score + DEFAULT_ORIENTATION_DOMINANT_MARGIN
            )
        )
        likely_issue = "insufficient_recent_motion"
        note = "Need more shared motion to score orientation hypotheses."
        if best_hypothesis is not None:
            if best_hypothesis.paired_candidate_count < DEFAULT_ORIENTATION_DIAGNOSTIC_MIN_PAIR_COUNT:
                likely_issue = "insufficient_time_aligned_pairs"
                note = (
                    "Recent thermal and visible detections do not overlap in time well "
                    "enough yet to score orientation confidently."
                )
            elif dominant and best_hypothesis.visible_eye != self.visible_eye:
                likely_issue = "visible_eye_pairing_candidate"
                note = (
                    f"Recent motion currently favors the {best_hypothesis.visible_eye} eye "
                    f"assumption over the configured {self.visible_eye} eye."
                )
            elif dominant and best_hypothesis.hypothesis_id != "as_is":
                likely_issue = "orientation_flip_candidate"
                note = (
                    f"Recent motion currently favors the {best_hypothesis.description.lower()} "
                    "hypothesis over the as-captured orientation."
                )
            elif best_hypothesis.reason is not None:
                likely_issue = best_hypothesis.reason
                note = (
                    "No hypothesis currently stands out; the best-scoring orientation still "
                    f"looks weak because {best_hypothesis.reason.replace('_', ' ')}."
                )
            else:
                likely_issue = "no_clear_orientation_winner"
                note = (
                    "No single orientation hypothesis clearly dominates yet. Try a broader "
                    "warm-hand motion through the overlap."
                )

        return {
            "available": bool(hypotheses),
            "configuredVisibleEye": self.visible_eye,
            "testedVisibleEyes": [eye for eye, _detections in visible_histories],
            "bestHypothesisId": (
                best_hypothesis.hypothesis_id if best_hypothesis is not None else None
            ),
            "bestVisibleEye": (
                best_hypothesis.visible_eye if best_hypothesis is not None else None
            ),
            "dominant": dominant,
            "likelyIssue": likely_issue,
            "note": note,
            "hypotheses": [hypothesis.to_dict() for hypothesis in hypotheses],
        }

    def _refresh_calibration_state_locked(self) -> None:
        if self.last_error is not None:
            self.calibration_state = "failed"
            self.calibration_state_note = self.last_error
            return
        if self.visible_source_state != "live":
            self.calibration_state = "waiting_for_visible_source"
            self.calibration_state_note = self.visible_source_note
            return
        if self.thermal_source_state != "live":
            self.calibration_state = "failed"
            self.calibration_state_note = self.thermal_source_note
            return
        if self.solve_in_progress:
            self.calibration_state = "solving"
            self.calibration_state_note = "Evaluating accepted calibration samples."
            return

        transform = self.latest_transform_estimate
        if transform is not None and transform.result_state in {"result_ready", "low_confidence"}:
            self.calibration_state = transform.result_state
            self.calibration_state_note = (
                transform.reason
                if transform.reason is not None
                else (
                    "Calibration result is ready."
                    if transform.result_state == "result_ready"
                    else "Latest calibration result is low confidence."
                )
            )
            return

        accepted_sample_count = len(self.matched_samples)
        if accepted_sample_count == 0:
            self.calibration_state = "waiting_for_motion"
            self.calibration_state_note = self._build_waiting_for_motion_note_locked()
            return

        self.calibration_state = "collecting_samples"
        sample_quality = self._build_sample_quality_summary_locked()
        if accepted_sample_count < DEFAULT_TRANSFORM_MIN_MATCH_COUNT:
            self.calibration_state_note = (
                f"Accepted {accepted_sample_count}/{DEFAULT_TRANSFORM_MIN_MATCH_COUNT} "
                "quality-matched samples; keep moving the warm target."
            )
            return
        if sample_quality["thermalSpreadPx"] < DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX:
            self.calibration_state_note = (
                "Accepted samples do not span enough thermal motion yet; move the warm "
                "target through more of the overlapping field of view."
            )
            return
        if sample_quality["visibleSpreadPx"] < DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX:
            self.calibration_state_note = (
                "Accepted samples do not span enough visible motion yet; move the "
                "target through more of the overlapping field of view."
            )
            return
        self.calibration_state_note = "Accepted samples are present; solver is waiting for a fresh solve cycle."

    def _build_waiting_for_motion_note_locked(self) -> str:
        overlap_readiness = self._build_overlap_readiness_locked()
        if overlap_readiness.get("state") == "overlapWeak":
            note = overlap_readiness.get("note")
            if isinstance(note, str) and note:
                return note
        if self.latest_visible_detection is None:
            if self.rejected_sample_reason_counts:
                top_reason, _count = self.rejected_sample_reason_counts.most_common(1)[0]
                return (
                    "Visible preview source is live, but accepted motion has not been "
                    f"found yet ({_format_sample_rejection_reason(top_reason)})."
                )
            return (
                "Visible preview source is live; wave a warm hand or fingertip through "
                "the overlapping thermal and visible field of view."
            )
        return "Waiting for a distinct moving hot target that matches the visible motion track."


class ThermalCalibrationClient:
    def __init__(self, *, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.last_seen_source_session_id: str | None = None
        self.last_seen_frame_index: int | None = None
        self.previous_raw_words: np.ndarray | None = None
        self.previous_detection: ThermalTargetDetection | None = None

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
        if source_session_id != self.last_seen_source_session_id:
            self.previous_raw_words = None
            self.previous_detection = None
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
            previous_raw_words=self.previous_raw_words,
            previous_detection=self.previous_detection,
        )
        self.last_seen_source_session_id = source_session_id
        self.last_seen_frame_index = frame_index
        self.previous_raw_words = raw_words.copy()
        if detection is not None:
            self.previous_detection = detection
        return detection


class VisibleCalibrationClient:
    def __init__(self, *, eye: str) -> None:
        self.eye = eye
        self.shared_memory_reader = PreviewSharedMemoryReader()
        self.last_source_discovery_at_ms = 0
        self.latest_runtime_config: PreviewPublisherRuntimeConfig | None = None
        self.previous_gray_small: np.ndarray | None = None
        self.previous_detection: VisibleTargetDetection | None = None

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
            previous_detection=self.previous_detection,
        )

    def update_previous_gray_small(self, gray_small: np.ndarray | None) -> None:
        self.previous_gray_small = gray_small

    def update_previous_detection(self, detection: VisibleTargetDetection | None) -> None:
        self.previous_detection = detection

    def _refresh_runtime_config_if_needed(self) -> None:
        now_ms = int(time.time() * 1000)
        if (
            self.latest_runtime_config is not None
            and now_ms - self.last_source_discovery_at_ms
            < DEFAULT_VISIBLE_SOURCE_DISCOVERY_INTERVAL_MS
        ):
            return
        next_runtime_config = discover_preview_publisher_runtime()
        if next_runtime_config != self.latest_runtime_config:
            self.previous_gray_small = None
            self.previous_detection = None
        self.latest_runtime_config = next_runtime_config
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
    previous_raw_words: np.ndarray | None = None,
    previous_detection: ThermalTargetDetection | None = None,
) -> ThermalTargetDetection | None:
    if raw_words.ndim != 2:
        return None

    raw_words_f32 = raw_words.astype(np.float32)
    blurred_words = cv2.GaussianBlur(raw_words_f32, (9, 9), 0)
    max_word = float(blurred_words.max())
    median_word = float(np.median(blurred_words))
    contrast_celsius = (max_word - median_word) / RAW_WORD_TO_CELSIUS_SCALE
    if contrast_celsius < DEFAULT_THERMAL_MIN_CONTRAST_C:
        return None

    percentile_word = float(np.percentile(blurred_words, 99.2))
    threshold_word = max(
        percentile_word,
        max_word - (DEFAULT_THERMAL_THRESHOLD_DELTA_C * RAW_WORD_TO_CELSIUS_SCALE),
    )
    hot_mask = (blurred_words >= threshold_word).astype(np.uint8)
    hot_mask = cv2.morphologyEx(hot_mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    hot_mask = cv2.dilate(hot_mask, np.ones((3, 3), np.uint8), iterations=1)

    delta_words: np.ndarray | None = None
    motion_delta_celsius: float | None = None
    candidate_mask = hot_mask
    if previous_raw_words is not None and previous_raw_words.shape == raw_words.shape:
        previous_blurred_words = cv2.GaussianBlur(
            previous_raw_words.astype(np.float32),
            (9, 9),
            0,
        )
        delta_words = cv2.absdiff(blurred_words, previous_blurred_words)
        motion_threshold_word = max(
            float(np.percentile(delta_words, 99.5)),
            DEFAULT_THERMAL_MIN_MOTION_DELTA_C * RAW_WORD_TO_CELSIUS_SCALE,
        )
        motion_mask = (delta_words >= motion_threshold_word).astype(np.uint8)
        motion_mask = cv2.morphologyEx(
            motion_mask,
            cv2.MORPH_OPEN,
            np.ones((3, 3), np.uint8),
        )
        motion_mask = cv2.dilate(motion_mask, np.ones((3, 3), np.uint8), iterations=1)
        moving_hot_mask = cv2.bitwise_and(hot_mask, motion_mask)
        if np.count_nonzero(moving_hot_mask) >= DEFAULT_THERMAL_MIN_BLOB_AREA_PX:
            candidate_mask = moving_hot_mask

    component_count, labels, stats, _ = cv2.connectedComponentsWithStats(candidate_mask, 8)
    if component_count <= 1:
        return None

    selected_label = _resolve_best_thermal_component_label(
        labels=labels,
        stats=stats,
        blurred_words=blurred_words,
        delta_words=delta_words,
        previous_detection=previous_detection,
    )
    if selected_label <= 0:
        return None

    component_mask = labels == selected_label
    blob_area_px = int(np.count_nonzero(component_mask))
    if blob_area_px < DEFAULT_THERMAL_MIN_BLOB_AREA_PX:
        return None
    area_ratio = blob_area_px / float(raw_words.shape[0] * raw_words.shape[1])
    if area_ratio > DEFAULT_THERMAL_MAX_BLOB_AREA_RATIO:
        return None

    weights = blurred_words * component_mask.astype(np.float32)
    moments = cv2.moments(weights)
    if moments["m00"] <= 0:
        return None

    centroid_x = float(moments["m10"] / moments["m00"])
    centroid_y = float(moments["m01"] / moments["m00"])
    component_motion_delta_words = (
        float(np.max(delta_words[component_mask])) if delta_words is not None else None
    )
    if component_motion_delta_words is not None:
        motion_delta_celsius = component_motion_delta_words / RAW_WORD_TO_CELSIUS_SCALE
        if motion_delta_celsius < DEFAULT_THERMAL_MIN_MOTION_DELTA_C:
            return None

    max_celsius = (max_word / RAW_WORD_TO_CELSIUS_SCALE) - RAW_WORD_TO_CELSIUS_OFFSET
    confidence = _clamp_confidence(
        min(
            1.0,
            (contrast_celsius / 6.0)
            * min(1.0, blob_area_px / 150.0)
            * (
                1.0
                if motion_delta_celsius is None
                else min(1.0, motion_delta_celsius / 2.0)
            ),
        )
    )
    bbox_x = int(stats[selected_label, cv2.CC_STAT_LEFT])
    bbox_y = int(stats[selected_label, cv2.CC_STAT_TOP])
    bbox_width = int(stats[selected_label, cv2.CC_STAT_WIDTH])
    bbox_height = int(stats[selected_label, cv2.CC_STAT_HEIGHT])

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
        area_ratio=round(area_ratio, 6),
        bbox_x=bbox_x,
        bbox_y=bbox_y,
        bbox_width=bbox_width,
        bbox_height=bbox_height,
        max_word=int(round(max_word)),
        max_celsius=round(max_celsius, 3),
        contrast_celsius=round(contrast_celsius, 3),
        motion_delta_celsius=(
            round(motion_delta_celsius, 3) if motion_delta_celsius is not None else None
        ),
        confidence=round(confidence, 3),
    )


def detect_visible_target_from_preview_frame(
    frame: PreviewSharedMemoryFrame,
    *,
    previous_gray_small: np.ndarray | None,
    previous_detection: VisibleTargetDetection | None = None,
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
    _, motion_mask = cv2.threshold(delta, 18, 255, cv2.THRESH_BINARY)
    motion_mask = cv2.morphologyEx(
        motion_mask,
        cv2.MORPH_OPEN,
        np.ones((3, 3), np.uint8),
    )
    motion_mask = cv2.dilate(motion_mask, np.ones((5, 5), np.uint8), iterations=1)

    component_count, labels, stats, _ = cv2.connectedComponentsWithStats(motion_mask, 8)
    if component_count <= 1:
        return None

    selected_label = _resolve_best_visible_component_label(
        labels=labels,
        stats=stats,
        delta=delta,
        previous_detection=previous_detection,
        resize_scale=resize_scale,
    )
    if selected_label <= 0:
        return None

    component_mask = labels == selected_label
    blob_area_px = int(np.count_nonzero(component_mask))
    if blob_area_px < DEFAULT_VISIBLE_MIN_MOTION_AREA_PX:
        return None
    area_ratio = blob_area_px / float(gray_small.shape[0] * gray_small.shape[1])
    if area_ratio > DEFAULT_VISIBLE_MAX_BLOB_AREA_RATIO:
        return None

    weights = delta.astype(np.float32) * component_mask.astype(np.float32)
    moments = cv2.moments(weights)
    if moments["m00"] <= 0:
        return None

    centroid_x_small = float(moments["m10"] / moments["m00"])
    centroid_y_small = float(moments["m01"] / moments["m00"])
    centroid_x = centroid_x_small / resize_scale
    centroid_y = centroid_y_small / resize_scale
    bbox_x_small = int(stats[selected_label, cv2.CC_STAT_LEFT])
    bbox_y_small = int(stats[selected_label, cv2.CC_STAT_TOP])
    bbox_width_small = int(stats[selected_label, cv2.CC_STAT_WIDTH])
    bbox_height_small = int(stats[selected_label, cv2.CC_STAT_HEIGHT])
    bbox_area = max(1, bbox_width_small * bbox_height_small)
    compactness = blob_area_px / float(bbox_area)
    mean_delta = float(np.mean(delta[component_mask]))
    max_delta = float(np.max(delta[component_mask]))
    if mean_delta < DEFAULT_VISIBLE_MIN_MEAN_DELTA:
        return None
    if compactness < DEFAULT_VISIBLE_MIN_COMPACTNESS:
        return None
    confidence = _clamp_confidence(
        min(
            1.0,
            (max_delta / 255.0)
            * min(1.0, blob_area_px / 1200.0)
            * min(1.0, compactness / 0.35),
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
        area_ratio=round(area_ratio, 6),
        bbox_x=int(round(bbox_x_small / resize_scale)),
        bbox_y=int(round(bbox_y_small / resize_scale)),
        bbox_width=int(round(bbox_width_small / resize_scale)),
        bbox_height=int(round(bbox_height_small / resize_scale)),
        mean_delta=round(mean_delta, 3),
        max_delta=round(max_delta, 3),
        compactness=round(compactness, 3),
        confidence=round(confidence, 3),
    )


def build_calibration_health_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    transform = snapshot.get("latestTransformEstimate")
    ready = bool(transform and transform.get("result_state") == "result_ready")
    overlap_readiness = snapshot.get("overlapReadiness") or {}
    return {
        "ok": snapshot.get("lastError") is None,
        "ready": ready,
        "healthState": snapshot.get("calibrationState"),
        "calibrationState": snapshot.get("calibrationState"),
        "calibrationStateNote": snapshot.get("calibrationStateNote"),
        "updatedAtMs": snapshot.get("updatedAtMs"),
        "serviceSessionId": snapshot.get("serviceSessionId"),
        "thermalSourceState": snapshot.get("thermalSourceState"),
        "visibleSourceState": snapshot.get("visibleSourceState"),
        "overlapReadinessState": snapshot.get("overlapReadinessState"),
        "overlapPhysicallyViable": overlap_readiness.get("physicallyViable"),
        "matchedSampleCount": snapshot.get("matchedSampleCount"),
        "rejectedSampleCount": snapshot.get("rejectedSampleCount"),
        "lastError": snapshot.get("lastError"),
    }


def build_calibration_status_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": snapshot.get("lastError") is None,
        "healthState": snapshot.get("calibrationState"),
        "calibrationState": snapshot.get("calibrationState"),
        "calibrationStateNote": snapshot.get("calibrationStateNote"),
        "serviceSessionId": snapshot.get("serviceSessionId"),
        "updatedAtMs": snapshot.get("updatedAtMs"),
        "visibleEye": snapshot.get("visibleEye"),
        "secondaryVisibleEye": snapshot.get("secondaryVisibleEye"),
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
        "rejectedSampleCount": snapshot.get("rejectedSampleCount"),
        "rejectedSamplesByReason": snapshot.get("rejectedSamplesByReason"),
        "sampleQuality": snapshot.get("sampleQuality"),
        "overlapReadinessState": snapshot.get("overlapReadinessState"),
        "overlapReadiness": snapshot.get("overlapReadiness"),
        "solveAttemptCount": snapshot.get("solveAttemptCount"),
        "solveSuccessCount": snapshot.get("solveSuccessCount"),
        "orientationDiagnostic": snapshot.get("orientationDiagnostic"),
        "recentRejectedSamples": snapshot.get("recentRejectedSamples"),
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
                "secondaryEye": snapshot.get("secondaryVisibleEye"),
                "runtimeState": snapshot.get("visibleSourceState"),
            },
        },
        "methods": {
            "thermalDetection": "moving_hot_region_threshold_blob_centroid_from_raw16",
            "visibleDetection": "continuity_biased_frame_difference_motion_blob_centroid_from_preview_jpeg",
            "pointMatching": "nearest_neighbor_by_monotonic_time_window_with_sample_quality_gating",
            "transformModel": "isotropic_scale_plus_translation_with_sanity_checks",
            "overlapReadiness": "recent_time_aligned_central_region_motion_heuristic",
            "orientationDiagnostic": "observational_flip_rotation_hypothesis_scoring",
        },
        "qualityGates": {
            "sampleAcceptance": {
                "maxTimeDeltaMs": DEFAULT_ACCEPTED_MATCH_WINDOW_MS,
                "minThermalStepPx": DEFAULT_MIN_ACCEPTED_THERMAL_STEP_PX,
                "minVisibleStepPx": DEFAULT_MIN_ACCEPTED_VISIBLE_STEP_PX,
                "minThermalContrastC": DEFAULT_THERMAL_MIN_CONTRAST_C,
                "minVisibleMeanDelta": DEFAULT_VISIBLE_MIN_MEAN_DELTA,
            },
            "solveAcceptance": {
                "minAcceptedSampleCount": DEFAULT_TRANSFORM_MIN_MATCH_COUNT,
                "minThermalSpreadPx": DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX,
                "minVisibleSpreadPx": DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX,
                "maxResidualRmsePx": DEFAULT_SOLVE_MAX_RESIDUAL_RMSE_PX,
                "minScale": DEFAULT_SOLVE_MIN_SCALE,
                "maxScale": DEFAULT_SOLVE_MAX_SCALE,
            },
            "overlapReadiness": {
                "lookbackMs": DEFAULT_OVERLAP_DIAGNOSTIC_LOOKBACK_MS,
                "maxTimeDeltaMs": DEFAULT_OVERLAP_DIAGNOSTIC_MAX_TIME_DELTA_MS,
                "minPairCount": DEFAULT_OVERLAP_DIAGNOSTIC_MIN_PAIR_COUNT,
                "centralRegionNormalized": {
                    "xMin": DEFAULT_OVERLAP_CENTRAL_REGION_MIN_NORMALIZED,
                    "xMax": DEFAULT_OVERLAP_CENTRAL_REGION_MAX_NORMALIZED,
                    "yMin": DEFAULT_OVERLAP_CENTRAL_REGION_MIN_NORMALIZED,
                    "yMax": DEFAULT_OVERLAP_CENTRAL_REGION_MAX_NORMALIZED,
                },
                "edgeMarginNormalized": DEFAULT_OVERLAP_EDGE_MARGIN_NORMALIZED,
                "minThermalMotionSpanPx": DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX,
                "minVisibleMotionSpanPx": DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX,
            },
            "orientationDiagnostic": {
                "lookbackMs": DEFAULT_ORIENTATION_DIAGNOSTIC_LOOKBACK_MS,
                "maxTimeDeltaMs": DEFAULT_ORIENTATION_DIAGNOSTIC_MAX_TIME_DELTA_MS,
                "minPairCount": DEFAULT_ORIENTATION_DIAGNOSTIC_MIN_PAIR_COUNT,
                "testedHypotheses": [hypothesis_id for hypothesis_id, _description in ORIENTATION_HYPOTHESES],
            },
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
    published = bool(transform and transform.get("published"))
    return {
        "ok": published,
        "serviceSessionId": snapshot.get("serviceSessionId"),
        "updatedAtMs": snapshot.get("updatedAtMs"),
        "resultState": snapshot.get("calibrationState"),
        "resultNote": snapshot.get("calibrationStateNote"),
        "solveValid": bool(transform and transform.get("solve_valid")),
        "published": published,
        "offsetX": transform.get("offset_x") if published else None,
        "offsetY": transform.get("offset_y") if published else None,
        "scale": transform.get("scale") if published else None,
        "confidence": transform.get("confidence") if published else None,
        "confidenceMetric": "heuristic_0_to_1",
        "residualRmsePx": transform.get("residual_rmse_px") if published else None,
        "transformModel": transform.get("model") if transform is not None else None,
        "matchedSampleCount": snapshot.get("matchedSampleCount"),
        "rejectedSampleCount": snapshot.get("rejectedSampleCount"),
        "sampleQuality": snapshot.get("sampleQuality"),
        "overlapReadinessState": snapshot.get("overlapReadinessState"),
        "overlapReadinessSummary": _build_overlap_readiness_summary(
            snapshot.get("overlapReadiness"),
        ),
        "orientationDiagnosticSummary": _build_orientation_diagnostic_summary(
            snapshot.get("orientationDiagnostic"),
        ),
        "candidateTransform": transform,
    }


def _filter_recent_detections_by_time(
    detections,
    *,
    reference_monotonic_ns: int,
    lookback_ms: float,
    minimum_confidence: float,
):
    minimum_monotonic_ns = max(
        0,
        reference_monotonic_ns - int(lookback_ms * 1_000_000.0),
    )
    return [
        detection
        for detection in detections
        if detection.monotonic_timestamp_ns >= minimum_monotonic_ns
        and detection.confidence >= minimum_confidence
    ]


def _build_orientation_candidate_pairs(
    *,
    thermal_candidates: list[ThermalTargetDetection],
    visible_candidates: list[VisibleTargetDetection],
    max_time_delta_ms: float,
) -> tuple[list[tuple[ThermalTargetDetection, VisibleTargetDetection, float]], int, int]:
    pair_candidates: list[tuple[float, int, int]] = []
    for thermal_index, thermal_detection in enumerate(thermal_candidates):
        for visible_index, visible_detection in enumerate(visible_candidates):
            delta_ms = abs(
                thermal_detection.monotonic_timestamp_ns
                - visible_detection.monotonic_timestamp_ns
            ) / 1_000_000.0
            if delta_ms <= max_time_delta_ms:
                pair_candidates.append((delta_ms, thermal_index, visible_index))
    pair_candidates.sort(key=lambda item: item[0])

    used_thermal_indexes: set[int] = set()
    used_visible_indexes: set[int] = set()
    paired_samples: list[tuple[ThermalTargetDetection, VisibleTargetDetection, float]] = []
    for delta_ms, thermal_index, visible_index in pair_candidates:
        if thermal_index in used_thermal_indexes or visible_index in used_visible_indexes:
            continue
        used_thermal_indexes.add(thermal_index)
        used_visible_indexes.add(visible_index)
        paired_samples.append(
            (
                thermal_candidates[thermal_index],
                visible_candidates[visible_index],
                round(delta_ms, 2),
            )
        )

    return (
        paired_samples,
        max(0, len(thermal_candidates) - len(used_thermal_indexes)),
        max(0, len(visible_candidates) - len(used_visible_indexes)),
    )


def _apply_orientation_hypothesis_to_point(
    *,
    x: float,
    y: float,
    width: int,
    height: int,
    hypothesis_id: str,
) -> tuple[float, float]:
    if hypothesis_id == "flip_x":
        return float((width - 1) - x), float(y)
    if hypothesis_id == "flip_y":
        return float(x), float((height - 1) - y)
    if hypothesis_id == "rotate_180":
        return float((width - 1) - x), float((height - 1) - y)
    return float(x), float(y)


def _score_orientation_hypothesis(
    *,
    hypothesis_id: str,
    description: str,
    visible_eye: str,
    candidate_pairs: list[tuple[ThermalTargetDetection, VisibleTargetDetection, float]],
    unpaired_thermal_count: int,
    unpaired_visible_count: int,
) -> OrientationHypothesisScore:
    if not candidate_pairs:
        return OrientationHypothesisScore(
            hypothesis_id=hypothesis_id,
            description=description,
            visible_eye=visible_eye,
            paired_candidate_count=0,
            unpaired_thermal_count=unpaired_thermal_count,
            unpaired_visible_count=unpaired_visible_count,
            average_time_delta_ms=None,
            max_time_delta_ms=None,
            thermal_spread_px=0.0,
            visible_spread_px=0.0,
            offset_x=None,
            offset_y=None,
            scale=None,
            residual_rmse_px=None,
            confidence=0.0,
            positive_scale=None,
            solve_valid=False,
            score=0.0,
            reason="no_time_aligned_pairs",
        )

    transformed_thermal_points: list[tuple[float, float]] = []
    visible_points: list[tuple[float, float]] = []
    time_deltas_ms = [delta_ms for _thermal, _visible, delta_ms in candidate_pairs]
    for thermal_detection, visible_detection, _delta_ms in candidate_pairs:
        transformed_thermal_points.append(
            _apply_orientation_hypothesis_to_point(
                x=thermal_detection.centroid_x,
                y=thermal_detection.centroid_y,
                width=thermal_detection.image_width,
                height=thermal_detection.image_height,
                hypothesis_id=hypothesis_id,
            )
        )
        visible_points.append(
            (
                float(visible_detection.centroid_x),
                float(visible_detection.centroid_y),
            )
        )

    thermal_points_array = np.asarray(transformed_thermal_points, dtype=np.float64)
    visible_points_array = np.asarray(visible_points, dtype=np.float64)
    paired_candidate_count = len(candidate_pairs)
    average_time_delta_ms = float(np.mean(time_deltas_ms))
    max_time_delta_ms = float(max(time_deltas_ms))
    thermal_spread_px = _compute_point_spread_px(thermal_points_array)
    visible_spread_px = _compute_point_spread_px(visible_points_array)
    if paired_candidate_count < DEFAULT_ORIENTATION_DIAGNOSTIC_MIN_PAIR_COUNT:
        return OrientationHypothesisScore(
            hypothesis_id=hypothesis_id,
            description=description,
            visible_eye=visible_eye,
            paired_candidate_count=paired_candidate_count,
            unpaired_thermal_count=unpaired_thermal_count,
            unpaired_visible_count=unpaired_visible_count,
            average_time_delta_ms=round(average_time_delta_ms, 2),
            max_time_delta_ms=round(max_time_delta_ms, 2),
            thermal_spread_px=round(thermal_spread_px, 3),
            visible_spread_px=round(visible_spread_px, 3),
            offset_x=None,
            offset_y=None,
            scale=None,
            residual_rmse_px=None,
            confidence=0.0,
            positive_scale=None,
            solve_valid=False,
            score=0.0,
            reason="insufficient_pairs",
        )

    design_matrix_rows: list[list[float]] = []
    observation_values: list[float] = []
    for thermal_point, visible_point in zip(thermal_points_array, visible_points_array):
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
            (thermal_points_array[:, 0] * scale) + offset_x,
            (thermal_points_array[:, 1] * scale) + offset_y,
        )
    )
    residuals = visible_points_array - predicted_visible_points
    residual_rmse_px = float(
        np.sqrt(np.mean(np.sum(np.square(residuals), axis=1)))
    )
    confidence = _compute_transform_confidence(
        matched_sample_count=paired_candidate_count,
        thermal_spread_px=thermal_spread_px,
        visible_spread_px=visible_spread_px,
        residual_rmse_px=residual_rmse_px,
        average_time_delta_ms=average_time_delta_ms,
    )
    validation_reason: str | None = None
    if thermal_spread_px < DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX:
        validation_reason = "thermal_spread_too_small"
    elif visible_spread_px < DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX:
        validation_reason = "visible_spread_too_small"
    if validation_reason is None:
        first_visible_detection = candidate_pairs[0][1]
        validation_reason = _validate_transform_solution(
            scale=scale,
            offset_x=offset_x,
            offset_y=offset_y,
            residual_rmse_px=residual_rmse_px,
            visible_width=first_visible_detection.image_width,
            visible_height=first_visible_detection.image_height,
        )
    solve_valid = validation_reason is None
    residual_factor = max(0.0, 1.0 - (residual_rmse_px / 60.0))
    spread_factor = min(1.0, thermal_spread_px / DEFAULT_SOLVE_MIN_THERMAL_SPREAD_PX) * min(
        1.0,
        visible_spread_px / DEFAULT_SOLVE_MIN_VISIBLE_SPREAD_PX,
    )
    time_factor = max(
        0.0,
        1.0 - (
            average_time_delta_ms
            / max(DEFAULT_ORIENTATION_DIAGNOSTIC_MAX_TIME_DELTA_MS, 1.0)
        ),
    )
    pair_factor = min(1.0, paired_candidate_count / 10.0)
    positive_scale_factor = 1.0 if scale > 0.0 else 0.2
    score = (
        (residual_factor * 0.40)
        + (spread_factor * 0.20)
        + (time_factor * 0.15)
        + (pair_factor * 0.15)
        + (positive_scale_factor * 0.10)
    )
    if not solve_valid:
        score *= 0.75 if scale > 0.0 else 0.45
    return OrientationHypothesisScore(
        hypothesis_id=hypothesis_id,
        description=description,
        visible_eye=visible_eye,
        paired_candidate_count=paired_candidate_count,
        unpaired_thermal_count=unpaired_thermal_count,
        unpaired_visible_count=unpaired_visible_count,
        average_time_delta_ms=round(average_time_delta_ms, 2),
        max_time_delta_ms=round(max_time_delta_ms, 2),
        thermal_spread_px=round(thermal_spread_px, 3),
        visible_spread_px=round(visible_spread_px, 3),
        offset_x=round(offset_x, 3),
        offset_y=round(offset_y, 3),
        scale=round(scale, 6),
        residual_rmse_px=round(residual_rmse_px, 3),
        confidence=round(confidence, 3),
        positive_scale=scale > 0.0,
        solve_valid=solve_valid,
        score=round(score, 3),
        reason=validation_reason,
    )


def _build_orientation_diagnostic_summary(orientation_diagnostic: Any) -> dict[str, Any] | None:
    if not isinstance(orientation_diagnostic, dict):
        return None
    return {
        "available": orientation_diagnostic.get("available"),
        "configuredVisibleEye": orientation_diagnostic.get("configuredVisibleEye"),
        "testedVisibleEyes": orientation_diagnostic.get("testedVisibleEyes"),
        "bestHypothesisId": orientation_diagnostic.get("bestHypothesisId"),
        "bestVisibleEye": orientation_diagnostic.get("bestVisibleEye"),
        "dominant": orientation_diagnostic.get("dominant"),
        "likelyIssue": orientation_diagnostic.get("likelyIssue"),
        "note": orientation_diagnostic.get("note"),
        "bestHypothesis": (
            orientation_diagnostic.get("hypotheses", [None])[0]
            if orientation_diagnostic.get("hypotheses")
            else None
        ),
    }


def _build_overlap_readiness_summary(overlap_readiness: Any) -> dict[str, Any] | None:
    if not isinstance(overlap_readiness, dict):
        return None
    return {
        "available": overlap_readiness.get("available"),
        "state": overlap_readiness.get("state"),
        "score": overlap_readiness.get("score"),
        "physicallyViable": overlap_readiness.get("physicallyViable"),
        "likelyIssue": overlap_readiness.get("likelyIssue"),
        "note": overlap_readiness.get("note"),
        "blockingFactors": overlap_readiness.get("blockingFactors"),
        "recommendedAction": overlap_readiness.get("recommendedAction"),
        "timeAlignedPairCount": overlap_readiness.get("timeAlignedPairCount"),
        "sharedCentralPairCount": overlap_readiness.get("sharedCentralPairCount"),
        "thermalMovingEnough": overlap_readiness.get("thermalMovingEnough"),
        "visibleMovingEnough": overlap_readiness.get("visibleMovingEnough"),
        "visibleMotionEdgeBiased": (
            overlap_readiness.get("checks", {}) or {}
        ).get("visibleMotionEdgeBiased"),
        "sharedCentralMotionReady": overlap_readiness.get("sharedCentralMotionReady"),
    }


def _build_overlap_blocking_factors(
    *,
    thermal_seen_recently: bool,
    visible_seen_recently: bool,
    thermal_moving_enough: bool,
    visible_moving_enough: bool,
    thermal_edge_biased: bool,
    visible_edge_biased: bool,
    time_aligned_pair_count: int,
    shared_central_pair_count: int,
) -> list[str]:
    blocking_factors: list[str] = []
    if not thermal_seen_recently:
        blocking_factors.append("missing_recent_thermal_detection")
    if not visible_seen_recently:
        blocking_factors.append("missing_recent_visible_detection")
    if thermal_seen_recently and not thermal_moving_enough:
        blocking_factors.append("thermal_motion_too_small")
    if visible_seen_recently and not visible_moving_enough:
        blocking_factors.append("visible_motion_too_small")
    if thermal_edge_biased:
        blocking_factors.append("thermal_target_edge_biased")
    if visible_edge_biased:
        blocking_factors.append("visible_target_edge_biased")
    if thermal_seen_recently and visible_seen_recently:
        if time_aligned_pair_count <= 0:
            blocking_factors.append("no_time_aligned_pairs")
        elif time_aligned_pair_count < DEFAULT_OVERLAP_DIAGNOSTIC_MIN_PAIR_COUNT:
            blocking_factors.append("insufficient_time_aligned_pairs")
        if shared_central_pair_count <= 0:
            blocking_factors.append("no_shared_central_motion")
        elif shared_central_pair_count < DEFAULT_OVERLAP_DIAGNOSTIC_MIN_PAIR_COUNT:
            blocking_factors.append("insufficient_shared_central_motion")
    return blocking_factors


def _choose_primary_overlap_issue(
    blocking_factors: list[str],
    *,
    fallback_issue: str,
) -> str:
    priority_to_issue = (
        ("missing_recent_thermal_detection", "missing_recent_thermal_detection"),
        ("missing_recent_visible_detection", "missing_recent_visible_detection"),
        ("visible_target_edge_biased", "visible_target_edge_biased"),
        ("thermal_target_edge_biased", "thermal_target_edge_biased"),
        ("thermal_motion_too_small", "thermal_motion_too_small"),
        ("visible_motion_too_small", "visible_motion_too_small"),
        ("no_time_aligned_pairs", "insufficient_time_aligned_pairs"),
        ("insufficient_time_aligned_pairs", "insufficient_time_aligned_pairs"),
        ("no_shared_central_motion", "shared_motion_outside_central_region"),
        ("insufficient_shared_central_motion", "shared_motion_outside_central_region"),
    )
    for blocking_factor, issue in priority_to_issue:
        if blocking_factor in blocking_factors:
            return issue
    return fallback_issue


def _build_overlap_readiness_note(
    *,
    physically_viable: bool,
    blocking_factors: list[str],
) -> str:
    if physically_viable:
        return (
            "Both sensors are seeing enough time-aligned central motion to make "
            "calibration attempts physically plausible."
        )
    if not blocking_factors:
        return (
            "Need recent thermal and visible detections before overlap readiness can "
            "be assessed."
        )
    fragments = [
        _format_overlap_blocking_factor(blocking_factor)
        for blocking_factor in blocking_factors[:3]
    ]
    return "Calibration is not physically viable yet: " + "; ".join(fragments) + "."


def _build_overlap_recommended_action(
    *,
    physically_viable: bool,
    blocking_factors: list[str],
) -> str:
    if physically_viable:
        return "Overlap looks plausible. If solves remain poor, revisit calibration motion quality next."
    priority_actions = {
        "missing_recent_thermal_detection": (
            "Use a warmer target or move it closer to the thermal sensor until the thermal "
            "detector sees steady motion."
        ),
        "missing_recent_visible_detection": (
            "Keep the scene steady and move one warm target through the middle of the visible "
            "preview until the visible detector sees it consistently."
        ),
        "visible_target_edge_biased": (
            "Reposition the setup or move the target through the middle of the visible view; "
            "edge-only visible motion usually means physical overlap is poor."
        ),
        "thermal_target_edge_biased": (
            "Move the warm target through the middle of the thermal view or adjust the thermal "
            "sensor aim."
        ),
        "thermal_motion_too_small": (
            "Move the warm target more slowly and broadly through the thermal view; the current "
            "thermal motion span is too small."
        ),
        "visible_motion_too_small": (
            "Move the warm target more slowly and broadly through the visible view; the current "
            "visible motion span is too small."
        ),
        "no_time_aligned_pairs": (
            "Stabilize the mounts and keep one warm target visible to both sensors at the same "
            "time; no recent detections line up in time yet."
        ),
        "insufficient_time_aligned_pairs": (
            "Keep one warm target visible to both sensors longer and reduce unrelated motion so "
            "more detections line up in time."
        ),
        "no_shared_central_motion": (
            "Bring the target back through the central shared region of both views before "
            "expecting calibration."
        ),
        "insufficient_shared_central_motion": (
            "Spend more time moving the warm target through the central shared region of both "
            "views."
        ),
    }
    for blocking_factor in (
        "missing_recent_thermal_detection",
        "missing_recent_visible_detection",
        "visible_target_edge_biased",
        "thermal_target_edge_biased",
        "thermal_motion_too_small",
        "visible_motion_too_small",
        "no_time_aligned_pairs",
        "insufficient_time_aligned_pairs",
        "no_shared_central_motion",
        "insufficient_shared_central_motion",
    ):
        if blocking_factor in blocking_factors:
            return priority_actions[blocking_factor]
    return (
        "Stabilize the mounts and move one obvious warm target slowly through the middle of "
        "both views before expecting calibration."
    )


def _format_overlap_blocking_factor(blocking_factor: str) -> str:
    return {
        "missing_recent_thermal_detection": "the thermal sensor is not seeing a recent confident hot target",
        "missing_recent_visible_detection": "the visible preview is not seeing a recent confident moving target",
        "thermal_motion_too_small": "thermal motion span is still too small",
        "visible_motion_too_small": "visible motion span is still too small",
        "thermal_target_edge_biased": "thermal detections are clustering near the image edges",
        "visible_target_edge_biased": "visible motion is clustering near the image edges",
        "no_time_aligned_pairs": "no recent thermal and visible detections line up in time",
        "insufficient_time_aligned_pairs": "too few recent thermal and visible detections line up in time",
        "no_shared_central_motion": "no recent time-aligned detections are shared in the preferred central region",
        "insufficient_shared_central_motion": "too few recent time-aligned detections are shared in the preferred central region",
    }.get(blocking_factor, blocking_factor.replace("_", " "))


def _build_recent_detection_region_summary(detections: list[Any]) -> dict[str, Any]:
    recent_detection_count = len(detections)
    if recent_detection_count == 0:
        return {
            "recentDetectionCount": 0,
            "centralDetectionCount": 0,
            "edgeDetectionCount": 0,
            "centralRatio": 0.0,
            "edgeRatio": 0.0,
            "motionSpanPx": 0.0,
            "centralMotionSpanPx": 0.0,
        }

    central_detections = [
        detection for detection in detections if _is_inside_preferred_central_region(detection)
    ]
    edge_detections = [detection for detection in detections if _is_near_image_edge(detection)]
    return {
        "recentDetectionCount": recent_detection_count,
        "centralDetectionCount": len(central_detections),
        "edgeDetectionCount": len(edge_detections),
        "centralRatio": len(central_detections) / float(recent_detection_count),
        "edgeRatio": len(edge_detections) / float(recent_detection_count),
        "motionSpanPx": round(_compute_detection_spread_px(detections), 3),
        "centralMotionSpanPx": round(_compute_detection_spread_px(central_detections), 3),
    }


def _is_inside_preferred_central_region(detection: Any) -> bool:
    width = max(float(getattr(detection, "image_width", 0)), 1.0)
    height = max(float(getattr(detection, "image_height", 0)), 1.0)
    normalized_x = float(getattr(detection, "centroid_x", 0.0)) / width
    normalized_y = float(getattr(detection, "centroid_y", 0.0)) / height
    return (
        DEFAULT_OVERLAP_CENTRAL_REGION_MIN_NORMALIZED
        <= normalized_x
        <= DEFAULT_OVERLAP_CENTRAL_REGION_MAX_NORMALIZED
        and DEFAULT_OVERLAP_CENTRAL_REGION_MIN_NORMALIZED
        <= normalized_y
        <= DEFAULT_OVERLAP_CENTRAL_REGION_MAX_NORMALIZED
    )


def _is_near_image_edge(detection: Any) -> bool:
    width = max(float(getattr(detection, "image_width", 0)), 1.0)
    height = max(float(getattr(detection, "image_height", 0)), 1.0)
    normalized_x = float(getattr(detection, "centroid_x", 0.0)) / width
    normalized_y = float(getattr(detection, "centroid_y", 0.0)) / height
    return (
        normalized_x <= DEFAULT_OVERLAP_EDGE_MARGIN_NORMALIZED
        or normalized_x >= (1.0 - DEFAULT_OVERLAP_EDGE_MARGIN_NORMALIZED)
        or normalized_y <= DEFAULT_OVERLAP_EDGE_MARGIN_NORMALIZED
        or normalized_y >= (1.0 - DEFAULT_OVERLAP_EDGE_MARGIN_NORMALIZED)
    )


def _compute_detection_spread_px(detections: list[Any]) -> float:
    if len(detections) < 2:
        return 0.0
    points = np.asarray(
        [
            [float(getattr(detection, "centroid_x", 0.0)), float(getattr(detection, "centroid_y", 0.0))]
            for detection in detections
        ],
        dtype=np.float64,
    )
    return _compute_point_spread_px(points)


def _resolve_best_thermal_component_label(
    *,
    labels: np.ndarray,
    stats: np.ndarray,
    blurred_words: np.ndarray,
    delta_words: np.ndarray | None,
    previous_detection: ThermalTargetDetection | None,
) -> int:
    best_label = 0
    best_score = 0.0
    for label in range(1, int(stats.shape[0])):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if area < DEFAULT_THERMAL_MIN_BLOB_AREA_PX:
            continue
        component_mask = labels == label
        mean_heat = float(np.mean(blurred_words[component_mask]))
        max_heat = float(np.max(blurred_words[component_mask]))
        motion_score = (
            float(np.mean(delta_words[component_mask])) / RAW_WORD_TO_CELSIUS_SCALE
            if delta_words is not None
            else 0.0
        )
        if previous_detection is not None:
            moments = cv2.moments(component_mask.astype(np.uint8))
            if moments["m00"] > 0:
                centroid_x = float(moments["m10"] / moments["m00"])
                centroid_y = float(moments["m01"] / moments["m00"])
                distance = hypot(
                    centroid_x - previous_detection.centroid_x,
                    centroid_y - previous_detection.centroid_y,
                )
                continuity_factor = 1.0 / (1.0 + (distance / 32.0))
            else:
                continuity_factor = 0.5
        else:
            continuity_factor = 1.0
        score = ((max_heat - mean_heat) / RAW_WORD_TO_CELSIUS_SCALE) + motion_score
        score *= max(0.3, continuity_factor) * min(1.0, area / 120.0)
        if score > best_score:
            best_label = label
            best_score = score
    return best_label


def _resolve_best_visible_component_label(
    *,
    labels: np.ndarray,
    stats: np.ndarray,
    delta: np.ndarray,
    previous_detection: VisibleTargetDetection | None,
    resize_scale: float,
) -> int:
    best_label = 0
    best_score = 0.0
    processed_area = float(delta.shape[0] * delta.shape[1])
    for label in range(1, int(stats.shape[0])):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if area < DEFAULT_VISIBLE_MIN_MOTION_AREA_PX:
            continue
        area_ratio = area / processed_area
        if area_ratio > DEFAULT_VISIBLE_MAX_BLOB_AREA_RATIO:
            continue
        bbox_width = int(stats[label, cv2.CC_STAT_WIDTH])
        bbox_height = int(stats[label, cv2.CC_STAT_HEIGHT])
        bbox_area = max(1, bbox_width * bbox_height)
        compactness = area / float(bbox_area)
        if compactness < DEFAULT_VISIBLE_MIN_COMPACTNESS:
            continue
        component_mask = labels == label
        mean_delta = float(np.mean(delta[component_mask]))
        if mean_delta < DEFAULT_VISIBLE_MIN_MEAN_DELTA:
            continue
        max_delta = float(np.max(delta[component_mask]))
        moments = cv2.moments(component_mask.astype(np.uint8))
        if moments["m00"] <= 0:
            continue
        centroid_x_small = float(moments["m10"] / moments["m00"])
        centroid_y_small = float(moments["m01"] / moments["m00"])
        if previous_detection is not None:
            distance = hypot(
                (centroid_x_small / resize_scale) - previous_detection.centroid_x,
                (centroid_y_small / resize_scale) - previous_detection.centroid_y,
            )
            continuity_factor = 1.0 / (1.0 + (distance / 120.0))
        else:
            continuity_factor = 1.0
        score = (mean_delta / 32.0) * min(1.0, area / 1600.0)
        score *= min(1.0, max_delta / 96.0) * max(0.4, continuity_factor)
        if score > best_score:
            best_label = label
            best_score = score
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
    average_time_delta_ms: float,
) -> float:
    sample_factor = min(1.0, matched_sample_count / 20.0)
    thermal_spread_factor = min(1.0, thermal_spread_px / 18.0)
    visible_spread_factor = min(1.0, visible_spread_px / 160.0)
    residual_factor = max(0.0, 1.0 - (residual_rmse_px / DEFAULT_SOLVE_MAX_RESIDUAL_RMSE_PX))
    time_factor = max(0.0, 1.0 - (average_time_delta_ms / DEFAULT_ACCEPTED_MATCH_WINDOW_MS))
    return _clamp_confidence(
        sample_factor
        * thermal_spread_factor
        * visible_spread_factor
        * residual_factor
        * max(0.35, time_factor)
    )


def _validate_transform_solution(
    *,
    scale: float,
    offset_x: float,
    offset_y: float,
    residual_rmse_px: float,
    visible_width: int | None,
    visible_height: int | None,
) -> str | None:
    if scale <= 0:
        return "negative_scale"
    if scale < DEFAULT_SOLVE_MIN_SCALE or scale > DEFAULT_SOLVE_MAX_SCALE:
        return "scale_out_of_range"
    if residual_rmse_px > DEFAULT_SOLVE_MAX_RESIDUAL_RMSE_PX:
        return "residual_too_high"
    if visible_width is not None and abs(offset_x) > (visible_width * DEFAULT_SOLVE_MAX_OFFSET_FACTOR):
        return "offset_x_out_of_range"
    if visible_height is not None and abs(offset_y) > (visible_height * DEFAULT_SOLVE_MAX_OFFSET_FACTOR):
        return "offset_y_out_of_range"
    return None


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


def _format_sample_rejection_reason(reason: str) -> str:
    return {
        "time_delta_too_large": "thermal and visible timestamps are too far apart",
        "thermal_target_low_confidence": "thermal blob confidence is too low",
        "visible_target_low_confidence": "visible motion confidence is too low",
        "thermal_target_not_distinct": "thermal blob is not distinct enough",
        "thermal_target_static": "thermal blob is too static",
        "thermal_target_too_broad": "thermal hotspot is too broad",
        "visible_motion_too_weak": "visible motion is too weak",
        "visible_motion_too_broad": "visible motion is too broad",
        "visible_motion_too_diffuse": "visible motion is too diffuse",
        "insufficient_thermal_motion": "thermal centroid movement is too small",
        "insufficient_visible_motion": "visible centroid movement is too small",
    }.get(reason, reason.replace("_", " "))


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
    secondary_visible_client = VisibleCalibrationClient(eye=state.secondary_visible_eye)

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
        threading.Thread(
            target=_secondary_visible_worker_loop,
            args=(state, secondary_visible_client, stop_event, sample_interval_ms),
            daemon=True,
            name="secondary-visible-orientation-worker",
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
                state.update_thermal_source_live(
                    source_session_id=thermal_client.last_seen_source_session_id,
                    note="Thermal source is live; waiting for a distinct moving hot target.",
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
                previous_detection=visible_client.previous_detection,
            )
            visible_client.update_previous_gray_small(gray_small)
            state.clear_error()
            if detection is not None:
                visible_client.update_previous_detection(detection)
                state.update_visible_detection(detection)
        except RuntimeError as error:
            state.update_error(f"Visible calibration source error: {error}")
            state.update_visible_source_waiting(
                "Visible preview source unavailable or waiting for motion."
            )
        stop_event.wait(sample_interval_ms / 1000.0)


def _secondary_visible_worker_loop(
    state: ThermalVisibleCalibrationState,
    visible_client: VisibleCalibrationClient,
    stop_event: threading.Event,
    sample_interval_ms: int,
) -> None:
    while not stop_event.is_set():
        try:
            visible_client._refresh_runtime_config_if_needed()  # noqa: SLF001
            source_state, _source_note = visible_client.source_state
            if source_state != "live":
                stop_event.wait(sample_interval_ms / 1000.0)
                continue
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
                previous_detection=visible_client.previous_detection,
            )
            visible_client.update_previous_gray_small(gray_small)
            if detection is not None:
                visible_client.update_previous_detection(detection)
                state.update_secondary_visible_detection(detection)
        except RuntimeError:
            pass
        stop_event.wait(sample_interval_ms / 1000.0)
