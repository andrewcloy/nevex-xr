from __future__ import annotations

import json
import os
import platform
import queue
import select
import shlex
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import vpi

from .config import AppConfig
from .preview_shared_memory import PreviewSharedMemoryConfig, PreviewSharedMemoryWriter
from .preview_stream_protocol import (
    encode_frame_message,
    encode_shared_memory_frame_message,
    encode_status_message,
)

PREVIEW_PUBLISHER_MODE = "stereo-preview-publisher"
PREVIEW_STATUS_EVENT_TYPE = "preview_status"
PREVIEW_FRAME_EVENT_TYPE = "preview_frame"
PREVIEW_IMAGE_MIME_TYPE = "image/jpeg"
JPEG_START_MARKER = b"\xff\xd8"
JPEG_END_MARKER = b"\xff\xd9"
JPEG_STREAM_BUFFER_LIMIT_BYTES = 16 * 1024 * 1024
PREVIEW_HARDWARE_JPEG_ENCODER = "nvjpegenc"
PREVIEW_SOFTWARE_JPEG_ENCODER = "jpegenc"
PREVIEW_HARDWARE_JPEG_CAPS = "video/x-raw(memory:NVMM),format=NV12"
PREVIEW_SOFTWARE_JPEG_CAPS = "video/x-raw,format=I420"
GST_INSPECT_PROBE_TIMEOUT_SECONDS = 2
PREVIEW_PIPELINE_STARTUP_PROBE_SECONDS = 2.0
PREVIEW_SINGLE_EYE_ENV_VAR = "NEVEX_XR_PREVIEW_SINGLE_EYE"
PREVIEW_SINGLE_EYE_LEFT = "left"
PREVIEW_SINGLE_EYE_RIGHT = "right"
PREVIEW_LOW_LATENCY_MODE_ENV_VAR = "NEVEX_XR_LOW_LATENCY_MODE"
PREVIEW_JPEG_QUALITY_ENV_VAR = "NEVEX_XR_JPEG_QUALITY"
PREVIEW_MAX_WIDTH_ENV_VAR = "NEVEX_XR_MAX_WIDTH"
PREVIEW_MAX_HEIGHT_ENV_VAR = "NEVEX_XR_MAX_HEIGHT"
PREVIEW_LOW_LATENCY_DEFAULT_JPEG_QUALITY = 45
PREVIEW_LOW_LATENCY_DEFAULT_MAX_WIDTH = 960
PREVIEW_LOW_LATENCY_DEFAULT_MAX_HEIGHT = 540
PREVIEW_SINGLE_EYE_TEE_NAME = "previewsingleeye"
PREVIEW_STAGE_PROBE_ENABLED_ENV_VAR = "NEVEX_XR_PREVIEW_STAGE_PROBE"
PREVIEW_STAGE_PROBE_TARGET_FRAMES_ENV_VAR = "NEVEX_XR_PREVIEW_STAGE_PROBE_TARGET_FRAMES"
PREVIEW_STAGE_PROBE_SUMMARY_PATH_ENV_VAR = "NEVEX_XR_PREVIEW_STAGE_PROBE_SUMMARY_PATH"
PREVIEW_STAGE_PROBE_DEFAULT_TARGET_FRAMES = 600
PREVIEW_EMITTER_MIN_WAIT_SECONDS = 0.001
PREVIEW_TIMING_DEBUG_ENV_VAR = "NEVEX_XR_PREVIEW_TIMING_DEBUG"
PREVIEW_CAPTURE_PTS_DEBUG_ENV_VAR = "NEVEX_XR_PREVIEW_CAPTURE_PTS_DEBUG"
PREVIEW_REQUIRE_APPSINK_LIVE_ENV_VAR = "NEVEX_XR_REQUIRE_APPSINK_LIVE"
PREVIEW_EDGE_WORKER_ENABLED_ENV_VAR = "NEVEX_XR_ENABLE_EDGE_WORKER"
PREVIEW_CAPTURE_PTS_SOURCE_UNAVAILABLE = (
    "unavailable_current_gst_launch_fdsink_preview_path"
)
PREVIEW_CAPTURE_PTS_SOURCE_GSTREAMER_PTS = "gstreamer_buffer_pts_clock_mapped_ms"
PREVIEW_CAPTURE_PTS_SOURCE_GSTREAMER_DTS = "gstreamer_buffer_dts_clock_mapped_ms"
PREVIEW_APPSINK_PULL_TIMEOUT_SECONDS = 0.25
PREVIEW_APPSINK_STARTUP_SAMPLE_POLL_SECONDS = 0.05
PREVIEW_LEFT_APPSINK_NAME = "previewleftsink"
PREVIEW_RIGHT_APPSINK_NAME = "previewrightsink"
PREVIEW_LEFT_SOURCE_NAME = "previewleftsource"
PREVIEW_RIGHT_SOURCE_NAME = "previewrightsource"
PREVIEW_SINGLE_EYE_SOURCE_NAME = "previewsinglesource"
PREVIEW_LEFT_POSTPROCESS_BALANCE_NAME = "previewleftbalance"
PREVIEW_RIGHT_POSTPROCESS_BALANCE_NAME = "previewrightbalance"
PREVIEW_SINGLE_EYE_POSTPROCESS_BALANCE_NAME = "previewsinglebalance"
PREVIEW_LEFT_CAPTURE_TEE_NAME = "previewleftcapturetee"
PREVIEW_RIGHT_CAPTURE_TEE_NAME = "previewrightcapturetee"
PREVIEW_SINGLE_EYE_CAPTURE_TEE_NAME = "previewsinglecapturetee"
PREVIEW_LEFT_EDGE_INPUT_APPSINK_NAME = "previewleftedgeinputsink"
PREVIEW_RIGHT_EDGE_INPUT_APPSINK_NAME = "previewrightedgeinputsink"
PREVIEW_SINGLE_EDGE_INPUT_APPSINK_NAME = "previewsingleedgeinputsink"
PREVIEW_LEFT_EDGE_INPUT_VALVE_NAME = "previewleftedgeinputvalve"
PREVIEW_RIGHT_EDGE_INPUT_VALVE_NAME = "previewrightedgeinputvalve"
PREVIEW_SINGLE_EDGE_INPUT_VALVE_NAME = "previewsingleedgeinputvalve"
PREVIEW_EDGE_WORKER_WIDTH = 512
PREVIEW_EDGE_WORKER_HEIGHT = 288
PREVIEW_EDGE_WORKER_INPUT_CAPS = (
    f"video/x-raw,format=GRAY8,width={PREVIEW_EDGE_WORKER_WIDTH},height={PREVIEW_EDGE_WORKER_HEIGHT}"
)
PREVIEW_EDGE_WORKER_JPEG_QUALITY = 50
PREVIEW_EDGE_WORKER_MAX_STALE_SEQUENCE_DELTA = 6
PREVIEW_EDGE_WORKER_MAX_ACCEPTABLE_AGE_MS = 150
PREVIEW_EDGE_FIRST_PAIR_MAX_STALE_SEQUENCE_DELTA = 4
PREVIEW_EDGE_FIRST_PAIR_MAX_ACCEPTABLE_AGE_MS = 120
PREVIEW_EDGE_PUBLISH_HOLD_SECONDS = 2.0
PREVIEW_EDGE_OVERLAY_REUSE_MAX_SEQUENCE_DELTA = 6
PREVIEW_EDGE_OVERLAY_REUSE_MAX_AGE_MS = 150
PREVIEW_EDGE_OVERLAY_SCOPE_ENV_VAR = "NEVEX_XR_PREVIEW_EDGE_OVERLAY_SCOPE"
PREVIEW_EDGE_OVERLAY_SCOPE_STEREO = "stereo"
PREVIEW_EDGE_OVERLAY_SCOPE_LEFT_ONLY = "left_only"
PREVIEW_EDGE_OVERLAY_SCOPE_RIGHT_ONLY = "right_only"
SUPPORTED_PREVIEW_EDGE_OVERLAY_SCOPES = {
    PREVIEW_EDGE_OVERLAY_SCOPE_STEREO,
    PREVIEW_EDGE_OVERLAY_SCOPE_LEFT_ONLY,
    PREVIEW_EDGE_OVERLAY_SCOPE_RIGHT_ONLY,
}
# EDGE MODE: hybrid live-video overlay
# preserve scene readability, do not black out base image
PREVIEW_EDGE_COMPOSITE_BASE_DIM_FACTOR = 0.82
PREVIEW_EDGE_COMPOSITE_MASK_THRESHOLD = 32
PREVIEW_EDGE_COMPOSITE_CONTOUR_ALPHA = 1.0
PREVIEW_EDGE_COMPOSITE_GLOW_ALPHA = 0.0
PREVIEW_EDGE_COMPOSITE_GLOW_KERNEL_SIZE = 3
PREVIEW_EDGE_COMPOSITE_COLOR_NAME = "green"
PREVIEW_EDGE_COMPOSITE_COLOR_PRESETS = {
    "amber": (0, 210, 255),
    "green": (0, 255, 96),
    "white": (255, 255, 255),
    "cyan": (255, 255, 0),
}
PREVIEW_EDGE_TEMPORAL_MODE = "decay_max_with_close"
PREVIEW_EDGE_TEMPORAL_HISTORY = 3
PREVIEW_EDGE_TEMPORAL_DECAY_ALPHA = 0.62
PREVIEW_EDGE_TEMPORAL_CLOSE_KERNEL_SIZE = 3
OPERATOR_MODE_NORMAL = "NORMAL"
OPERATOR_MODE_EDGE_DETECT = "EDGE_DETECT"
OPERATOR_MODE_THERMAL_OVERLAY = "THERMAL_OVERLAY"
OPERATOR_MODE_THERMAL_ONLY = "THERMAL_ONLY"
SUPPORTED_OPERATOR_MODES = {
    OPERATOR_MODE_NORMAL,
    OPERATOR_MODE_EDGE_DETECT,
    OPERATOR_MODE_THERMAL_OVERLAY,
    OPERATOR_MODE_THERMAL_ONLY,
}
SNAPSHOT_OUTPUT_DIRECTORY_NAME = "nevex_snapshots"
PREVIEW_CONTROL_POLL_TIMEOUT_SECONDS = 0.25
NVARGUS_EDGE_ENHANCEMENT_OFF = 0
NVARGUS_EDGE_ENHANCEMENT_HIGH_QUALITY = 2


@dataclass(frozen=True)
class PreviewPublisherEyeMetadata:
    eye: str
    sequence_id: int
    received_at_ms: int
    mime_type: str
    image_width: int
    image_height: int
    byte_size: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PreviewPublisherFrameHeader:
    event_type: str
    mode: str
    transport_mode: str
    frame_id: int
    timestamp_ms: int
    published_at_ms: int
    profile_name: str
    publish_fps: float
    left: PreviewPublisherEyeMetadata
    right: PreviewPublisherEyeMetadata
    shared_memory: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PreviewPublisherStatusEvent:
    event_type: str
    preview_state: str
    status_text: str
    timestamp_ms: int
    profile_name: str
    publish_fps: float
    frames_emitted: int
    last_frame_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _EyeFrame:
    eye: str
    sequence_id: int
    received_at_ms: int
    jpeg_bytes: bytes
    image_width: int
    image_height: int
    source_kind: str = "camera_jpeg"
    read_completed_at_ns: int | None = None
    parsed_at_ns: int | None = None
    recorded_at_ns: int | None = None
    capture_pts_ms: int | None = None
    capture_pts_source: str | None = None


@dataclass(frozen=True)
class _PairedPreviewFrame:
    frame_id: int
    timestamp_ms: int
    left: _EyeFrame
    right: _EyeFrame
    formed_at_ns: int | None = None


@dataclass(frozen=True)
class _EdgeWorkerInputFrame:
    eye: str
    sequence_id: int
    received_at_ms: int
    image_width: int
    image_height: int
    gray_bytes: bytes
    capture_pts_ms: int | None = None
    capture_pts_source: str | None = None


@dataclass(frozen=True)
class _EdgeThresholdSettings:
    strong_threshold: float
    weak_threshold: float


@dataclass(frozen=True)
class _EdgeHotpathTiming:
    decode_ms: float
    canny_ms: float
    composite_ms: float
    encode_ms: float
    total_ms: float


@dataclass(frozen=True)
class _EdgeOverlayFrame:
    eye: str
    source_camera_sequence_id: int
    source_camera_received_at_ms: int
    rendered_at_ms: int
    jpeg_bytes: bytes
    image_width: int
    image_height: int


@dataclass(frozen=True)
class _PreviewJpegPipelineVariant:
    encoder_name: str
    caps: str
    bypass_nvvidconv: bool
    description: str


@dataclass(frozen=True)
class _PreviewPublisherProcessInfo:
    pid: int
    ppid: int
    command_text: str


@dataclass(frozen=True)
class _PreviewFrameEmitTiming:
    emit_started_at_ns: int
    shared_memory_write_duration_ns: int | None
    frame_transport_write_duration_ns: int
    frame_emit_completed_at_ns: int


@dataclass(frozen=True)
class _PreviewStageProbeConfig:
    target_frames: int
    summary_path: Path


@dataclass(frozen=True)
class PreviewOperatorState:
    mode: str = OPERATOR_MODE_NORMAL
    brightness: float = 1.0
    gain: float = 1.0
    edge_threshold: float = 0.2


@dataclass(frozen=True)
class _SnapshotSaveTask:
    frame_id: int
    timestamp_ms: int
    left_jpeg_bytes: bytes
    right_jpeg_bytes: bytes


class PreviewOperatorStateStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = PreviewOperatorState()

    def snapshot(self) -> PreviewOperatorState:
        return self._state

    def apply_update(self, changes: dict[str, Any]) -> tuple[PreviewOperatorState, dict[str, Any]]:
        with self._lock:
            current_state = self._state
            next_mode = current_state.mode
            next_brightness = current_state.brightness
            next_gain = current_state.gain
            next_edge_threshold = current_state.edge_threshold
            applied_changes: dict[str, Any] = {}

            raw_mode = changes.get("mode")
            if isinstance(raw_mode, str):
                normalized_mode = raw_mode.strip().upper()
                if normalized_mode in SUPPORTED_OPERATOR_MODES:
                    next_mode = normalized_mode
            if next_mode != current_state.mode:
                applied_changes["mode"] = next_mode

            brightness = _coerce_finite_float(changes.get("brightness"))
            if brightness is not None:
                next_brightness = _clamp_float(brightness, 0.5, 2.0)
            if next_brightness != current_state.brightness:
                applied_changes["brightness"] = next_brightness

            gain = _coerce_finite_float(changes.get("gain"))
            if gain is not None:
                next_gain = _clamp_float(gain, 0.5, 3.0)
            if next_gain != current_state.gain:
                applied_changes["gain"] = next_gain

            edge_threshold = _coerce_finite_float(changes.get("edge_threshold"))
            if edge_threshold is not None:
                next_edge_threshold = _clamp_float(edge_threshold, 0.0, 1.0)
            if next_edge_threshold != current_state.edge_threshold:
                applied_changes["edge_threshold"] = next_edge_threshold

            next_state = PreviewOperatorState(
                mode=next_mode,
                brightness=next_brightness,
                gain=next_gain,
                edge_threshold=next_edge_threshold,
            )
            self._state = next_state
            return (next_state, applied_changes)


class PersistentStereoPreviewPublisher:
    def __init__(
        self,
        config: AppConfig,
        publish_fps: float,
        logger: Any,
        shared_memory_config: PreviewSharedMemoryConfig | None = None,
    ) -> None:
        self.config = config
        self.publish_fps = publish_fps
        self.publish_interval_seconds = 1.0 / publish_fps
        self.stall_threshold_seconds = max(self.publish_interval_seconds * 4.0, 1.0)
        self.logger = logger
        self.shared_memory_config = shared_memory_config
        self.shared_memory_writer = (
            PreviewSharedMemoryWriter(shared_memory_config)
            if shared_memory_config is not None
            else None
        )

        self.stop_event = threading.Event()
        self.stdout_lock = threading.Lock()
        self.eye_condition = threading.Condition()
        self.pair_condition = threading.Condition()
        self.edge_input_condition = threading.Condition()
        self.state_lock = threading.Lock()

        self.pipeline_process: subprocess.Popen[bytes] | None = None
        self.left_stream_fd: int | None = None
        self.right_stream_fd: int | None = None
        self.gst = None
        self.gst_pipeline = None
        self.gst_bus = None
        self.left_appsink = None
        self.right_appsink = None
        self.left_camera_source = None
        self.right_camera_source = None
        self.left_postprocess_balance = None
        self.right_postprocess_balance = None
        self.left_edge_input_appsink = None
        self.right_edge_input_appsink = None
        self.single_edge_input_appsink = None
        self.left_edge_input_valve = None
        self.right_edge_input_valve = None
        self.single_edge_input_valve = None
        self.threads: list[threading.Thread] = []

        self.left_camera_frame_sequence_id = 0
        self.right_camera_frame_sequence_id = 0
        self.latest_left_camera_frame: _EyeFrame | None = None
        self.latest_right_camera_frame: _EyeFrame | None = None
        self.last_consumed_left_camera_frame_sequence_id = 0
        self.last_consumed_right_camera_frame_sequence_id = 0

        self.left_sequence_id = 0
        self.right_sequence_id = 0
        self.latest_left_frame: _EyeFrame | None = None
        self.latest_right_frame: _EyeFrame | None = None
        self.last_paired_left_sequence_id = 0
        self.last_paired_right_sequence_id = 0

        self.latest_pair_version = 0
        self.latest_pair: _PairedPreviewFrame | None = None
        self.last_pair_received_monotonic: float | None = None
        self.last_emitted_pair_version = 0
        self.last_emitted_frame_id: int | None = None
        self.next_frame_id = 0
        self.frames_emitted = 0
        self.current_state = "unavailable"
        self.current_status_text = "Preview publisher idle."
        self.fatal_error_message: str | None = None
        self.preview_pipeline_variants = _resolve_preview_jpeg_pipeline_variants(
            gst_inspect_binary=self.config.runtime.gst_inspect_binary,
            flip_method=self.config.camera.flip_method,
        )
        self.preview_pipeline_variant = self.preview_pipeline_variants[0]
        self.low_latency_mode_enabled = _env_var_enabled(PREVIEW_LOW_LATENCY_MODE_ENV_VAR)
        self.single_eye_measurement_eye = _resolve_preview_single_eye_measurement_eye()
        (
            self.preview_output_width,
            self.preview_output_height,
            self.preview_jpeg_quality,
        ) = _resolve_preview_output_settings(
            width=self.config.camera.width,
            height=self.config.camera.height,
            configured_jpeg_quality=self.config.output.preview_jpeg_quality,
            low_latency_mode_enabled=self.low_latency_mode_enabled,
        )
        self.capture_transport_mode = "uninitialized"
        self.capture_transport_fallback_active = False
        self.live_source_kind = "real_live"
        self.stage_probe = _resolve_preview_stage_probe(logger=self.logger)
        self.edge_worker_enabled = _env_var_enabled(
            PREVIEW_EDGE_WORKER_ENABLED_ENV_VAR
        )
        self.edge_overlay_scope = _resolve_preview_edge_overlay_scope()
        self.capture_pts_debug_enabled = _env_var_enabled(
            PREVIEW_CAPTURE_PTS_DEBUG_ENV_VAR
        )
        self.require_appsink_live = _env_var_enabled(
            PREVIEW_REQUIRE_APPSINK_LIVE_ENV_VAR
        )
        self.timing_debug_enabled = _env_var_enabled(PREVIEW_TIMING_DEBUG_ENV_VAR) or (
            self.capture_pts_debug_enabled
        )
        if self.capture_pts_debug_enabled:
            self.logger.info(
                "Jetson preview capture-PTS debug enabled: env=%s transport=python_gstreamer_appsink",
                PREVIEW_CAPTURE_PTS_DEBUG_ENV_VAR,
            )
        if self.timing_debug_enabled:
            self.logger.info(
                "Jetson preview timing debug enabled: env=%s capture_pts_source=%s",
                PREVIEW_TIMING_DEBUG_ENV_VAR,
                PREVIEW_CAPTURE_PTS_SOURCE_UNAVAILABLE,
            )
        self.operator_state_store = PreviewOperatorStateStore()
        self.snapshot_save_queue: queue.Queue[_SnapshotSaveTask | None] = queue.Queue()
        self.pending_snapshot_lock = threading.Lock()
        self.pending_snapshot_requests = 0
        self.warned_live_control_runtime_unavailable = False
        self.warned_thermal_mode_unavailable = False
        self.edge_worker_backend = _create_edge_contour_renderer_backend()
        self.edge_worker_log_pending = False
        self.edge_pipeline_replaced_logged = False
        self.last_edge_apply_signature: tuple[str, float] | None = None
        self.last_edge_worker_skip_log_monotonic = 0.0
        self.last_edge_hotpath_log_monotonic = 0.0
        self.edge_publish_active = False
        self.edge_pending_keep_normal_logged = False
        self.last_edge_first_pair_log_monotonic = 0.0
        self.edge_first_pair_log_pending = False
        self.edge_temporal_log_pending = False
        self.last_edge_publish_state_logged: str | None = None
        self.last_edge_suppress_log_monotonic = 0.0
        self.last_edge_publish_success_monotonic: float | None = None
        self.edge_hold_started_monotonic: float | None = None
        self.edge_hold_reason: str | None = None
        self.previous_left_edge_mask_small: np.ndarray | None = None
        self.previous_right_edge_mask_small: np.ndarray | None = None
        self.edge_overlay_lock = threading.Lock()
        self.latest_left_edge_overlay_frame: _EdgeOverlayFrame | None = None
        self.latest_right_edge_overlay_frame: _EdgeOverlayFrame | None = None
        self.last_edge_overlay_scope_logged: str | None = None
        self.last_edge_mask_update_log_monotonic = 0.0
        self.last_edge_base_live_log_monotonic = 0.0
        self.last_edge_mask_reuse_log_monotonic = 0.0
        self.last_edge_composite_live_log_monotonic = 0.0
        self.camera_stream_started_logged = False
        self.camera_stream_stopped_logged = False

    def run(self) -> int:
        if platform.system() != "Linux":
            self.logger.error("Preview publisher requires Linux. Current host: %s", platform.system())
            return 1

        if self.low_latency_mode_enabled:
            self.logger.info(
                "JETSON LOW LATENCY MODE enabled env=%s size=%sx%s quality=%s max_width=%s max_height=%s",
                PREVIEW_LOW_LATENCY_MODE_ENV_VAR,
                self.preview_output_width,
                self.preview_output_height,
                self.preview_jpeg_quality,
                os.environ.get(PREVIEW_MAX_WIDTH_ENV_VAR, "").strip()
                or PREVIEW_LOW_LATENCY_DEFAULT_MAX_WIDTH,
                os.environ.get(PREVIEW_MAX_HEIGHT_ENV_VAR, "").strip()
                or PREVIEW_LOW_LATENCY_DEFAULT_MAX_HEIGHT,
            )
        if self.single_eye_measurement_eye is not None:
            self.logger.info(
                "JETSON SINGLE EYE MODE enabled eye=%s env=%s",
                self.single_eye_measurement_eye,
                PREVIEW_SINGLE_EYE_ENV_VAR,
            )
        if self.require_appsink_live:
            self.logger.info(
                "JETSON LIVE PATH REQUIRE_APPSINK enabled env=%s",
                PREVIEW_REQUIRE_APPSINK_LIVE_ENV_VAR,
            )
        emit_starting_status_after_capture_start = self.require_appsink_live
        if not emit_starting_status_after_capture_start:
            self._emit_status("starting", "Starting Jetson preview publisher.")
        try:
            self._cleanup_conflicting_preview_publishers()
            if self.shared_memory_writer is not None:
                self.shared_memory_writer.open()
            self._start_preview_capture_runtime()
            if emit_starting_status_after_capture_start:
                self._emit_status("starting", "Starting Jetson preview publisher.")
            self._start_worker_threads()

            while not self.stop_event.is_set():
                if self.fatal_error_message is not None:
                    raise RuntimeError(self.fatal_error_message)
                if self.gst_pipeline is not None:
                    self._poll_appsink_pipeline_bus(timeout_seconds=0.25)
                elif self.pipeline_process is not None:
                    return_code = self.pipeline_process.poll()
                    if return_code is not None:
                        raise RuntimeError(
                            f"Jetson preview pipeline exited unexpectedly with code {return_code}.",
                        )
                    time.sleep(0.25)
            if self.fatal_error_message is not None:
                raise RuntimeError(self.fatal_error_message)
        except KeyboardInterrupt:
            self.logger.info("Preview publisher interrupted; shutting down.")
            self._try_emit_status("stopped", "Jetson preview publisher stopped.")
            return 0
        except Exception as error:
            self.logger.error("Preview publisher failed: %s", error)
            self._try_emit_status("stopped", f"Jetson preview publisher failed: {error}")
            return 1
        finally:
            self.stop()

        self._try_emit_status("stopped", "Jetson preview publisher stopped.")
        return 0

    def _log_live_path(self) -> None:
        single_eye_mode = (
            self.single_eye_measurement_eye
            if self.single_eye_measurement_eye is not None
            else "stereo"
        )
        reported_source = (
            "fallback" if self.capture_transport_fallback_active else self.live_source_kind
        )
        self.logger.info(
            "JETSON LIVE PATH backend=preview_publisher frame_provider=paired_eye_frames image_mode=jpeg_stereo_publish low_latency_mode=%s single_eye_mode=%s source=%s capture_transport=%s fallback_active=%s require_appsink_live=%s preview_output=%sx%s jpeg_quality=%s",
            "enabled" if self.low_latency_mode_enabled else "disabled",
            single_eye_mode,
            reported_source,
            self.capture_transport_mode,
            "yes" if self.capture_transport_fallback_active else "no",
            "enabled" if self.require_appsink_live else "disabled",
            self.preview_output_width,
            self.preview_output_height,
            self.preview_jpeg_quality,
        )

    def _start_preview_capture_runtime(self) -> None:
        self.logger.info(
            "JETSON CAMERA INIT START transport=appsink profile=%s sensors=(%s,%s) resolution=%sx%s fps=%s",
            self.config.active_profile.name,
            self.config.camera.left_sensor_id,
            self.config.camera.right_sensor_id,
            self.preview_output_width,
            self.preview_output_height,
            self.config.camera.fps,
        )
        try:
            self._start_appsink_pipeline()
            self.capture_transport_mode = "appsink"
            self.capture_transport_fallback_active = False
            self.logger.info(
                "JETSON CAMERA INIT SUCCESS transport=appsink profile=%s",
                self.config.active_profile.name,
            )
            self._log_live_path()
            return
        except Exception as error:
            self.logger.warning(
                "JETSON CAMERA INIT FAILURE transport=appsink reason=%s",
                error,
            )
            self._reset_gst_pipeline_state()
            if self.require_appsink_live:
                self.capture_transport_mode = "appsink"
                self.capture_transport_fallback_active = False
                self.logger.error(
                    "JETSON LIVE PATH FAILURE appsink_unavailable fallback_blocked=yes reason=%s",
                    error,
                )
                self.logger.error(
                    "JETSON LIVE PATH EXITING because intended low-latency path is unavailable"
                )
                raise RuntimeError(
                    f"Required appsink live path is unavailable ({PREVIEW_REQUIRE_APPSINK_LIVE_ENV_VAR}=1); fallback blocked. {error}"
                ) from error
            if self.capture_pts_debug_enabled:
                raise
            self.logger.warning(
                "Jetson preview appsink path unavailable; falling back to gst-launch JPEG path: %s",
                error,
            )

        self.logger.info(
            "JETSON CAMERA INIT START transport=gst_launch_fallback profile=%s sensors=(%s,%s) resolution=%sx%s fps=%s",
            self.config.active_profile.name,
            self.config.camera.left_sensor_id,
            self.config.camera.right_sensor_id,
            self.preview_output_width,
            self.preview_output_height,
            self.config.camera.fps,
        )
        try:
            self._start_pipeline_process()
            self.capture_transport_mode = "gst_launch_fallback"
            self.capture_transport_fallback_active = True
        except Exception as error:
            self.logger.error(
                "JETSON CAMERA INIT FAILURE transport=gst_launch_fallback reason=%s",
                error,
            )
            raise
        self.logger.info(
            "JETSON CAMERA INIT SUCCESS transport=gst_launch_fallback profile=%s",
            self.config.active_profile.name,
        )
        self._log_live_path()

    def _cleanup_conflicting_preview_publishers(self) -> None:
        conflicting_processes = _list_preview_publisher_processes(
            exclude_pid=os.getpid()
        )
        if not conflicting_processes:
            return

        self.logger.warning(
            "Preview publisher found %s older instance(s); stopping them before Argus startup.",
            len(conflicting_processes),
        )
        for process_info in conflicting_processes:
            _terminate_preview_publisher_process(
                process_info,
                logger=self.logger,
                shutdown_grace_seconds=self.config.runtime.shutdown_grace_seconds,
            )

        # Let Argus release the camera path before starting the new pipeline.
        time.sleep(0.5)

    def stop(self) -> None:
        self._log_camera_stream_stop("publisher_stop")
        self.stop_event.set()
        self.snapshot_save_queue.put(None)
        with self.eye_condition:
            self.eye_condition.notify_all()
        with self.pair_condition:
            self.pair_condition.notify_all()
        with self.edge_input_condition:
            self.edge_input_condition.notify_all()

        if self.pipeline_process is not None and self.pipeline_process.poll() is None:
            try:
                self.pipeline_process.send_signal(signal.SIGINT)
                self.pipeline_process.wait(timeout=self.config.runtime.shutdown_grace_seconds)
            except Exception:
                try:
                    self.pipeline_process.terminate()
                    self.pipeline_process.wait(timeout=self.config.runtime.shutdown_grace_seconds)
                except Exception:
                    self.pipeline_process.kill()
                    self.pipeline_process.wait(timeout=2)
        self.pipeline_process = None

        self._reset_gst_pipeline_state()

        for stream_fd_name in ("left_stream_fd", "right_stream_fd"):
            stream_fd = getattr(self, stream_fd_name)
            if stream_fd is not None:
                try:
                    os.close(stream_fd)
                except OSError:
                    pass
                setattr(self, stream_fd_name, None)

        for thread in self.threads:
            thread.join(timeout=1.0)
        self.threads.clear()
        if self.shared_memory_writer is not None:
            self.shared_memory_writer.close()
        if self.stage_probe is not None:
            self.stage_probe.flush_summary()

    def _reset_gst_pipeline_state(self) -> None:
        if self.gst_pipeline is not None and self.gst is not None:
            try:
                self.gst_pipeline.set_state(self.gst.State.NULL)
            except Exception:
                pass
        self.gst_pipeline = None
        self.gst_bus = None
        self.left_appsink = None
        self.right_appsink = None
        self.left_camera_source = None
        self.right_camera_source = None

    def _start_pipeline_process(self) -> None:
        left_stream_fd, left_write_fd = os.pipe()
        right_stream_fd, right_write_fd = os.pipe()
        self.left_stream_fd = left_stream_fd
        self.right_stream_fd = right_stream_fd

        environment = os.environ.copy()
        if self.config.runtime.gst_debug is not None:
            environment["GST_DEBUG"] = str(self.config.runtime.gst_debug)

        startup_errors: list[str] = []
        try:
            if self.single_eye_measurement_eye is not None:
                self.logger.info(
                    "Jetson preview publisher single-eye measurement mode: eye=%s sensor_id=%s env=%s mirrored_to_stereo_outputs=true",
                    self.single_eye_measurement_eye,
                    self._resolve_single_eye_measurement_sensor_id(),
                    PREVIEW_SINGLE_EYE_ENV_VAR,
                )
            for variant_index, variant in enumerate(self.preview_pipeline_variants):
                self.preview_pipeline_variant = variant
                command = self._build_publisher_command(left_write_fd, right_write_fd)
                self.logger.info(
                    "Jetson preview publisher JPEG path: encoder=%s caps=%s bypass_nvvidconv=%s description=%s",
                    variant.encoder_name,
                    variant.caps,
                    variant.bypass_nvvidconv,
                    variant.description,
                )
                self.logger.info("Jetson preview publisher command: %s", " ".join(command))
                try:
                    candidate_process = subprocess.Popen(
                        command,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        env=environment,
                        pass_fds=(left_write_fd, right_write_fd),
                    )
                except OSError as error:
                    raise RuntimeError(
                        f"Could not start the Jetson preview pipeline: {error}"
                    ) from error

                time.sleep(PREVIEW_PIPELINE_STARTUP_PROBE_SECONDS)
                if candidate_process.poll() is None:
                    self.pipeline_process = candidate_process
                    return

                error_detail = _read_process_stderr_snapshot(candidate_process)
                startup_errors.append(
                    f"{variant.description} exited during startup with code {candidate_process.returncode}. {error_detail}".strip()
                )
                self.logger.warning(
                    "Jetson preview publisher path failed during startup: %s",
                    startup_errors[-1],
                )
                if variant_index >= len(self.preview_pipeline_variants) - 1:
                    break

            raise RuntimeError(" ".join(startup_errors))
        finally:
            os.close(left_write_fd)
            os.close(right_write_fd)

    def _start_worker_threads(self) -> None:
        if self.gst_pipeline is not None:
            self._start_thread(
                "left-preview-appsink", self._read_eye_appsink, "left", self.left_appsink
            )
            self._start_thread(
                "right-preview-appsink",
                self._read_eye_appsink,
                "right",
                self.right_appsink,
            )
            if self.single_edge_input_appsink is not None:
                self._start_thread(
                    "single-preview-edge-input-appsink",
                    self._read_single_edge_input_appsink,
                    self.single_edge_input_appsink,
                )
            elif self.left_edge_input_appsink is not None and self.right_edge_input_appsink is not None:
                self._start_thread(
                    "left-preview-edge-input-appsink",
                    self._read_edge_input_appsink,
                    "left",
                    self.left_edge_input_appsink,
                )
                self._start_thread(
                    "right-preview-edge-input-appsink",
                    self._read_edge_input_appsink,
                    "right",
                    self.right_edge_input_appsink,
                )
        else:
            self._start_thread(
                "left-preview-reader", self._read_eye_stream, "left", self.left_stream_fd
            )
            self._start_thread(
                "right-preview-reader",
                self._read_eye_stream,
                "right",
                self.right_stream_fd,
            )
        self._start_thread("preview-edge-worker", self._process_edge_frames_loop)
        self._start_thread("preview-pairer", self._pair_frames_loop)
        self._start_thread("preview-emitter", self._emit_frames_loop)
        self._start_thread("preview-control-reader", self._read_control_commands_loop)
        self._start_thread("preview-snapshot-saver", self._snapshot_saver_loop)
        if self.pipeline_process is not None:
            self._start_thread("preview-stderr", self._stream_pipeline_stderr)

    def _start_thread(self, name: str, target, *args) -> None:
        thread = threading.Thread(target=target, args=args, name=name, daemon=True)
        thread.start()
        self.threads.append(thread)

    def _log_camera_stream_start(
        self,
        *,
        source_kind: str,
        eye: str,
        image_width: int,
        image_height: int,
    ) -> None:
        if self.camera_stream_started_logged:
            return
        self.camera_stream_started_logged = True
        self.logger.info(
            "JETSON CAMERA STREAM START source=%s eye=%s size=%sx%s profile=%s",
            source_kind,
            eye,
            image_width,
            image_height,
            self.config.active_profile.name,
        )

    def _log_camera_stream_stop(self, reason: str) -> None:
        if self.camera_stream_stopped_logged:
            return
        self.camera_stream_stopped_logged = True
        self.logger.info(
            "JETSON CAMERA STREAM STOP reason=%s profile=%s",
            reason,
            self.config.active_profile.name,
        )

    def _read_control_commands_loop(self) -> None:
        control_stream = sys.stdin.buffer
        try:
            control_fd = control_stream.fileno()
        except Exception:
            return

        try:
            while not self.stop_event.is_set():
                readable, _, _ = select.select(
                    [control_fd], [], [], PREVIEW_CONTROL_POLL_TIMEOUT_SECONDS
                )
                if not readable:
                    continue

                raw_line = control_stream.readline()
                if not raw_line:
                    return

                command_text = raw_line.decode("utf-8", errors="replace").strip()
                if command_text == "":
                    continue
                self.logger.info("JETSON CONTROL STDIN RECEIVED raw_line=%s", command_text)

                try:
                    command = json.loads(command_text)
                except Exception as error:
                    self.logger.warning(
                        "Ignoring invalid preview control command JSON: %s",
                        error,
                    )
                    continue

                self._handle_control_command(command)
        except Exception as error:
            if not self.stop_event.is_set():
                self.logger.warning("Preview control command reader stopped: %s", error)

    def _handle_control_command(self, command: Any) -> None:
        if not isinstance(command, dict):
            self.logger.warning(
                "Ignoring preview control command with unsupported payload type: %s",
                type(command).__name__,
            )
            return

        command_type = command.get("type")
        if command_type == "control":
            self._handle_operator_control_update(command)
            return
        if command_type == "snapshot":
            self._handle_snapshot_request()
            return

        self.logger.warning(
            "Ignoring unsupported preview control command type: %r",
            command_type,
        )

    def _handle_operator_control_update(self, command: dict[str, Any]) -> None:
        next_state, applied_changes = self.operator_state_store.apply_update(command)
        if not applied_changes:
            self.logger.info(
                "JETSON CONTROL APPLIED no_material_change=true state=%s",
                _format_operator_state_for_log(next_state),
            )
            return

        if "gain" in applied_changes and next_state.mode == OPERATOR_MODE_EDGE_DETECT:
            self.edge_worker_log_pending = True
            self.logger.info(
                "JETSON EDGE GAIN-CHANGE STRESS gain=%.3f brightness=%.3f edge_threshold=%.3f",
                next_state.gain,
                next_state.brightness,
                next_state.edge_threshold,
            )

        live_controls_applied = self._apply_operator_state_to_runtime(next_state)
        applied_summary = ", ".join(
            f"{key}={value}" for key, value in applied_changes.items()
        )
        self.logger.info(
            "JETSON CONTROL APPLIED changes=%s live_controls_applied=%s state=%s",
            applied_summary,
            "yes" if live_controls_applied else "no",
            _format_operator_state_for_log(next_state),
        )
        self.logger.info("Jetson operator state updated: %s", applied_summary)
        self._emit_status(
            "live",
            (
                "Jetson operator controls updated. "
                f"mode={next_state.mode} "
                f"brightness={next_state.brightness:.2f} "
                f"gain={next_state.gain:.2f} "
                f"edge_threshold={next_state.edge_threshold:.2f}"
            ),
        )

    def _apply_operator_state_to_runtime(self, state: PreviewOperatorState) -> bool:
        brightness_requested = _clamp_float(state.brightness, 0.5, 2.0)
        gain_requested = _clamp_float(state.gain, 0.5, 3.0)
        brightness_exposure_compensation = _map_brightness_to_exposure_compensation(
            brightness_requested
        )
        brightness_digital_boost = _map_brightness_to_digital_gain_boost(
            brightness_requested
        )
        analog_gain_value = _map_gain_to_analog_gain(gain_requested)
        gain_digital_value = _map_gain_to_digital_gain(gain_requested)
        final_digital_gain_value = _resolve_final_digital_gain(
            brightness_digital_boost=brightness_digital_boost,
            gain_digital_value=gain_digital_value,
        )
        analog_gain_range = _format_fixed_gain_range(analog_gain_value)
        digital_gain_range = _format_fixed_gain_range(final_digital_gain_value)
        if state.mode in {OPERATOR_MODE_THERMAL_OVERLAY, OPERATOR_MODE_THERMAL_ONLY}:
            if not self.warned_thermal_mode_unavailable:
                self.warned_thermal_mode_unavailable = True
                self.logger.warning("thermal mode requested but not available")

        self.logger.info(
            "JETSON BRIGHTNESS APPLY requested=%.3f mapped=%.3f property=exposurecompensation brightness_digital_boost=%.3f",
            brightness_requested,
            brightness_exposure_compensation,
            brightness_digital_boost,
        )
        self.logger.info(
            "JETSON GAIN APPLY requested=%.3f mapped_gainrange=%s mapped_ispdigitalgainrange=%s gain_digital_component=%.3f",
            gain_requested,
            analog_gain_range,
            digital_gain_range,
            gain_digital_value,
        )
        postprocess_active = self._apply_postprocess_brightness_factor(
            brightness_requested=brightness_requested,
            gain_requested=gain_requested,
        )
        edge_worker_active = self._apply_edge_worker_mode_to_runtime(state)

        sources = self._resolve_camera_sources_for_control()
        if not sources:
            if not self.warned_live_control_runtime_unavailable:
                self.warned_live_control_runtime_unavailable = True
                self.logger.warning(
                    "Preview live image controls are unavailable on the fallback publisher path."
                )
            self.logger.warning(
                "JETSON BRIGHTNESS APPLY RESULT state_only_fallback requested=%.3f mapped=%.3f",
                brightness_requested,
                brightness_exposure_compensation,
            )
            self.logger.warning(
                "JETSON GAIN APPLY RESULT state_only_fallback requested=%.3f mapped_gainrange=%s mapped_ispdigitalgainrange=%s",
                gain_requested,
                analog_gain_range,
                digital_gain_range,
            )
            return postprocess_active or edge_worker_active

        self.warned_live_control_runtime_unavailable = False
        try:
            for source in sources:
                self._apply_operator_state_to_camera_source(
                    source=source,
                    state=state,
                    brightness_exposure_compensation=brightness_exposure_compensation,
                    analog_gain_range=analog_gain_range,
                    digital_gain_range=digital_gain_range,
                )
        except Exception as error:
            self.logger.warning(
                "JETSON BRIGHTNESS APPLY RESULT failure requested=%.3f mapped=%.3f error=%s",
                brightness_requested,
                brightness_exposure_compensation,
                error,
            )
            self.logger.warning(
                "JETSON GAIN APPLY RESULT failure requested=%.3f mapped_gainrange=%s mapped_ispdigitalgainrange=%s error=%s",
                gain_requested,
                analog_gain_range,
                digital_gain_range,
                error,
            )
            self.logger.warning("Could not apply live operator state: %s", error)
            return postprocess_active or edge_worker_active
        self.logger.info(
            "JETSON BRIGHTNESS APPLY RESULT success requested=%.3f mapped=%.3f",
            brightness_requested,
            brightness_exposure_compensation,
        )
        self.logger.info(
            "JETSON GAIN APPLY RESULT success requested=%.3f mapped_gainrange=%s mapped_ispdigitalgainrange=%s",
            gain_requested,
            analog_gain_range,
            digital_gain_range,
        )
        if state.mode == OPERATOR_MODE_EDGE_DETECT:
            return edge_worker_active
        return True

    def _resolve_camera_sources_for_control(self) -> list[Any]:
        sources: list[Any] = []
        for candidate in (self.left_camera_source, self.right_camera_source):
            if candidate is None:
                continue
            if any(existing is candidate for existing in sources):
                continue
            sources.append(candidate)
        return sources

    def _resolve_edge_input_valves(self) -> list[Any]:
        valves: list[Any] = []
        for candidate in (
            self.left_edge_input_valve,
            self.right_edge_input_valve,
            self.single_edge_input_valve,
        ):
            if candidate is None:
                continue
            if any(existing is candidate for existing in valves):
                continue
            valves.append(candidate)
        return valves

    def _resolve_postprocess_balance_elements(self) -> list[Any]:
        elements: list[Any] = []
        for candidate in (self.left_postprocess_balance, self.right_postprocess_balance):
            if candidate is None:
                continue
            if any(existing is candidate for existing in elements):
                continue
            elements.append(candidate)
        return elements

    def _apply_postprocess_brightness_factor(
        self,
        *,
        brightness_requested: float,
        gain_requested: float,
    ) -> bool:
        postprocess_factor = _resolve_postprocess_brightness_factor(
            brightness_requested=brightness_requested,
            gain_requested=gain_requested,
        )
        balance_brightness = _map_postprocess_factor_to_balance_brightness(
            postprocess_factor
        )
        balance_contrast = _map_postprocess_factor_to_balance_contrast(postprocess_factor)
        balance_elements = self._resolve_postprocess_balance_elements()
        if not balance_elements:
            self.logger.info(
                "JETSON POST BRIGHTNESS APPLY factor=%.3f active=no reason=balance_elements_unavailable",
                postprocess_factor,
            )
            return False

        try:
            for balance_element in balance_elements:
                balance_element.set_property("brightness", balance_brightness)
                balance_element.set_property("contrast", balance_contrast)
                balance_element.set_property("saturation", 1.0)
        except Exception as error:
            self.logger.warning(
                "JETSON POST BRIGHTNESS APPLY factor=%.3f active=no error=%s",
                postprocess_factor,
                error,
            )
            return False

        self.logger.info(
            "JETSON POST BRIGHTNESS APPLY factor=%.3f active=yes method=videobalance_pre_encode balance_brightness=%.3f balance_contrast=%.3f",
            postprocess_factor,
            balance_brightness,
            balance_contrast,
        )
        return True

    def _apply_edge_worker_mode_to_runtime(self, state: PreviewOperatorState) -> bool:
        edge_requested = state.mode == OPERATOR_MODE_EDGE_DETECT
        edge_threshold = _clamp_float(state.edge_threshold, 0.0, 1.0)
        if not edge_requested:
            self.edge_worker_log_pending = False
            self.last_edge_apply_signature = None
            self.edge_publish_active = False
            self.edge_pending_keep_normal_logged = False
            self.edge_first_pair_log_pending = False
            self.edge_temporal_log_pending = False
            self.last_edge_publish_success_monotonic = None
            self.edge_hold_started_monotonic = None
            self.edge_hold_reason = None
            self.previous_left_edge_mask_small = None
            self.previous_right_edge_mask_small = None
            with self.edge_overlay_lock:
                self.latest_left_edge_overlay_frame = None
                self.latest_right_edge_overlay_frame = None
            return False

        edge_threshold_settings = _resolve_edge_threshold_settings(edge_threshold)
        edge_signature = (
            state.mode,
            round(edge_threshold, 3),
            self.edge_worker_backend.backend_name,
            self.edge_overlay_scope,
        )
        if edge_signature != self.last_edge_apply_signature:
            self.logger.info(
                "JETSON EDGE MODE ACTIVE style=hybrid_live_video_overlay backend=%s contour_color=%s",
                self.edge_worker_backend.backend_name,
                PREVIEW_EDGE_COMPOSITE_COLOR_NAME,
            )
            self._log_edge_overlay_scope(force=True)
            self.logger.info(
                "JETSON EDGE TEMPORAL MODE active mode=%s history=%s",
                PREVIEW_EDGE_TEMPORAL_MODE,
                PREVIEW_EDGE_TEMPORAL_HISTORY,
            )
            self.logger.info(
                "JETSON EDGE TEMPORAL STRENGTH decay_alpha=%.2f close_kernel=%s",
                PREVIEW_EDGE_TEMPORAL_DECAY_ALPHA,
                PREVIEW_EDGE_TEMPORAL_CLOSE_KERNEL_SIZE,
            )
            self.logger.info(
                "JETSON EDGE THRESHOLD APPLY threshold=%.3f backend=%s strong=%.1f weak=%.1f working_size=%sx%s",
                edge_threshold,
                self.edge_worker_backend.backend_name,
                edge_threshold_settings.strong_threshold,
                edge_threshold_settings.weak_threshold,
                PREVIEW_EDGE_WORKER_WIDTH,
                PREVIEW_EDGE_WORKER_HEIGHT,
            )
            self.edge_worker_log_pending = True
            self.edge_temporal_log_pending = True
            self.last_edge_apply_signature = edge_signature
        self.edge_publish_active = False
        self.edge_pending_keep_normal_logged = False
        self.edge_first_pair_log_pending = False
        self.last_edge_publish_success_monotonic = None
        self.edge_hold_started_monotonic = None
        self.edge_hold_reason = None
        with self.edge_input_condition:
            self.edge_input_condition.notify_all()
        return True

    def _edge_mode_requested(self) -> bool:
        return self.operator_state_store.snapshot().mode == OPERATOR_MODE_EDGE_DETECT

    def _log_edge_overlay_scope(self, *, force: bool = False) -> None:
        if not force and self.last_edge_overlay_scope_logged == self.edge_overlay_scope:
            return
        self.last_edge_overlay_scope_logged = self.edge_overlay_scope
        self.logger.info("JETSON EDGE OVERLAY SCOPE %s", self.edge_overlay_scope)

    def _overlay_scope_applies_to_eye(self, eye: str) -> bool:
        if self.edge_overlay_scope == PREVIEW_EDGE_OVERLAY_SCOPE_STEREO:
            return True
        if self.edge_overlay_scope == PREVIEW_EDGE_OVERLAY_SCOPE_LEFT_ONLY:
            return eye == "left"
        if self.edge_overlay_scope == PREVIEW_EDGE_OVERLAY_SCOPE_RIGHT_ONLY:
            return eye == "right"
        return True

    def _update_latest_edge_overlay_pair(
        self,
        *,
        left_source_camera_sequence_id: int,
        left_source_camera_received_at_ms: int,
        left_jpeg_bytes: bytes,
        left_image_width: int,
        left_image_height: int,
        right_source_camera_sequence_id: int,
        right_source_camera_received_at_ms: int,
        right_jpeg_bytes: bytes,
        right_image_width: int,
        right_image_height: int,
    ) -> None:
        rendered_at_ms = int(time.time() * 1000)
        left_overlay_frame = _EdgeOverlayFrame(
            eye="left",
            source_camera_sequence_id=left_source_camera_sequence_id,
            source_camera_received_at_ms=left_source_camera_received_at_ms,
            rendered_at_ms=rendered_at_ms,
            jpeg_bytes=left_jpeg_bytes,
            image_width=left_image_width,
            image_height=left_image_height,
        )
        right_overlay_frame = _EdgeOverlayFrame(
            eye="right",
            source_camera_sequence_id=right_source_camera_sequence_id,
            source_camera_received_at_ms=right_source_camera_received_at_ms,
            rendered_at_ms=rendered_at_ms,
            jpeg_bytes=right_jpeg_bytes,
            image_width=right_image_width,
            image_height=right_image_height,
        )
        with self.edge_overlay_lock:
            self.latest_left_edge_overlay_frame = left_overlay_frame
            self.latest_right_edge_overlay_frame = right_overlay_frame

    def _update_latest_edge_overlay_eye(
        self,
        *,
        eye: str,
        source_camera_sequence_id: int,
        source_camera_received_at_ms: int,
        jpeg_bytes: bytes,
        image_width: int,
        image_height: int,
    ) -> None:
        overlay_frame = _EdgeOverlayFrame(
            eye=eye,
            source_camera_sequence_id=source_camera_sequence_id,
            source_camera_received_at_ms=source_camera_received_at_ms,
            rendered_at_ms=int(time.time() * 1000),
            jpeg_bytes=jpeg_bytes,
            image_width=image_width,
            image_height=image_height,
        )
        with self.edge_overlay_lock:
            if eye == "left":
                self.latest_left_edge_overlay_frame = overlay_frame
            else:
                self.latest_right_edge_overlay_frame = overlay_frame

    def _maybe_log_edge_mask_update(
        self,
        *,
        left_sequence_id: int,
        right_sequence_id: int,
    ) -> None:
        now = time.monotonic()
        if not self.edge_worker_log_pending and (
            now - self.last_edge_mask_update_log_monotonic < 1.0
        ):
            return
        self.last_edge_mask_update_log_monotonic = now
        self.logger.info(
            "JETSON EDGE MASK UPDATE seq=left:%s,right:%s",
            left_sequence_id,
            right_sequence_id,
        )

    def _maybe_log_edge_base_live_publish(self, *, reason: str) -> None:
        now = time.monotonic()
        if now - self.last_edge_base_live_log_monotonic < 1.0:
            return
        self.last_edge_base_live_log_monotonic = now
        self.logger.info("JETSON EDGE BASE LIVE publish reason=%s", reason)

    def _maybe_log_edge_mask_reuse(
        self,
        *,
        eye: str,
        stale_age_ms: int,
        mask_sequence_id: int,
    ) -> None:
        now = time.monotonic()
        if now - self.last_edge_mask_reuse_log_monotonic < 1.0:
            return
        self.last_edge_mask_reuse_log_monotonic = now
        self.logger.info(
            "JETSON EDGE MASK REUSE stale_age_ms=%s eye=%s mask_seq=%s",
            stale_age_ms,
            eye,
            mask_sequence_id,
        )

    def _maybe_log_edge_composite_live(
        self,
        *,
        base_left_sequence_id: int,
        base_right_sequence_id: int,
        mask_left_sequence_id: str | int,
        mask_right_sequence_id: str | int,
    ) -> None:
        now = time.monotonic()
        if not self.edge_worker_log_pending and (
            now - self.last_edge_composite_live_log_monotonic < 1.0
        ):
            return
        self.last_edge_composite_live_log_monotonic = now
        self.logger.info(
            "JETSON EDGE COMPOSITE LIVE base_seq=left:%s,right:%s mask_seq=left:%s,right:%s",
            base_left_sequence_id,
            base_right_sequence_id,
            mask_left_sequence_id,
            mask_right_sequence_id,
        )

    def _build_overlay_output_eye_frame(
        self,
        *,
        base_eye_frame: _EyeFrame,
        overlay_frame: _EdgeOverlayFrame,
    ) -> _EyeFrame:
        return _EyeFrame(
            eye=base_eye_frame.eye,
            sequence_id=base_eye_frame.sequence_id,
            received_at_ms=base_eye_frame.received_at_ms,
            jpeg_bytes=overlay_frame.jpeg_bytes,
            image_width=overlay_frame.image_width,
            image_height=overlay_frame.image_height,
            source_kind="edge_overlay",
            read_completed_at_ns=base_eye_frame.read_completed_at_ns,
            parsed_at_ns=base_eye_frame.parsed_at_ns,
            recorded_at_ns=base_eye_frame.recorded_at_ns,
            capture_pts_ms=base_eye_frame.capture_pts_ms,
            capture_pts_source=base_eye_frame.capture_pts_source,
        )

    def _resolve_overlay_output_eye_frame(
        self,
        *,
        base_eye_frame: _EyeFrame,
        overlay_frame: _EdgeOverlayFrame | None,
        pair_timestamp_ms: int,
    ) -> tuple[_EyeFrame | None, str | None, int | None]:
        if overlay_frame is None:
            return (None, "no_mask_available", None)
        if overlay_frame.source_camera_sequence_id > base_eye_frame.sequence_id:
            return (
                None,
                "mask_ahead_of_base",
                overlay_frame.source_camera_sequence_id,
            )

        sequence_gap = max(
            0, base_eye_frame.sequence_id - overlay_frame.source_camera_sequence_id
        )
        stale_age_ms = max(
            0,
            pair_timestamp_ms - overlay_frame.source_camera_received_at_ms,
        )
        if (
            sequence_gap > PREVIEW_EDGE_OVERLAY_REUSE_MAX_SEQUENCE_DELTA
            or stale_age_ms > PREVIEW_EDGE_OVERLAY_REUSE_MAX_AGE_MS
        ):
            return (
                None,
                "mask_too_stale",
                overlay_frame.source_camera_sequence_id,
            )

        if sequence_gap > 0 or stale_age_ms > 0:
            self._maybe_log_edge_mask_reuse(
                eye=base_eye_frame.eye,
                stale_age_ms=stale_age_ms,
                mask_sequence_id=overlay_frame.source_camera_sequence_id,
            )
        return (
            self._build_overlay_output_eye_frame(
                base_eye_frame=base_eye_frame,
                overlay_frame=overlay_frame,
            ),
            None,
            overlay_frame.source_camera_sequence_id,
        )

    def _resolve_edge_output_pair(
        self,
        pair: _PairedPreviewFrame,
    ) -> _PairedPreviewFrame:
        if not self._edge_mode_requested():
            return pair
        self._log_edge_overlay_scope()

        with self.edge_overlay_lock:
            left_overlay_frame = self.latest_left_edge_overlay_frame
            right_overlay_frame = self.latest_right_edge_overlay_frame

        left_scope_enabled = self._overlay_scope_applies_to_eye("left")
        right_scope_enabled = self._overlay_scope_applies_to_eye("right")
        left_output_frame = pair.left
        right_output_frame = pair.right
        left_mask_sequence_id: str | int = "-"
        right_mask_sequence_id: str | int = "-"
        applied_left_overlay = False
        applied_right_overlay = False
        first_selected_failure_reason: str | None = None

        if left_scope_enabled:
            (
                candidate_left_output_frame,
                left_failure_reason,
                left_overlay_sequence_id,
            ) = self._resolve_overlay_output_eye_frame(
                base_eye_frame=pair.left,
                overlay_frame=left_overlay_frame,
                pair_timestamp_ms=pair.timestamp_ms,
            )
            if candidate_left_output_frame is None:
                first_selected_failure_reason = left_failure_reason
            else:
                left_output_frame = candidate_left_output_frame
                left_mask_sequence_id = (
                    "-"
                    if left_overlay_sequence_id is None
                    else left_overlay_sequence_id
                )
                applied_left_overlay = True

        if right_scope_enabled:
            (
                candidate_right_output_frame,
                right_failure_reason,
                right_overlay_sequence_id,
            ) = self._resolve_overlay_output_eye_frame(
                base_eye_frame=pair.right,
                overlay_frame=right_overlay_frame,
                pair_timestamp_ms=pair.timestamp_ms,
            )
            if candidate_right_output_frame is None and first_selected_failure_reason is None:
                first_selected_failure_reason = right_failure_reason
            else:
                if candidate_right_output_frame is not None:
                    right_output_frame = candidate_right_output_frame
                    right_mask_sequence_id = (
                        "-"
                        if right_overlay_sequence_id is None
                        else right_overlay_sequence_id
                    )
                    applied_right_overlay = True

        if self.edge_overlay_scope == PREVIEW_EDGE_OVERLAY_SCOPE_STEREO:
            if not (applied_left_overlay and applied_right_overlay):
                self._maybe_log_edge_base_live_publish(
                    reason=first_selected_failure_reason or "no_mask_available"
                )
                return pair
        elif left_scope_enabled and not applied_left_overlay:
            self._maybe_log_edge_base_live_publish(
                reason=first_selected_failure_reason or "no_mask_available"
            )
            return pair
        elif right_scope_enabled and not applied_right_overlay:
            self._maybe_log_edge_base_live_publish(
                reason=first_selected_failure_reason or "no_mask_available"
            )
            return pair

        self._maybe_log_edge_composite_live(
            base_left_sequence_id=pair.left.sequence_id,
            base_right_sequence_id=pair.right.sequence_id,
            mask_left_sequence_id=left_mask_sequence_id,
            mask_right_sequence_id=right_mask_sequence_id,
        )
        return _PairedPreviewFrame(
            frame_id=pair.frame_id,
            timestamp_ms=pair.timestamp_ms,
            left=left_output_frame,
            right=right_output_frame,
            formed_at_ns=pair.formed_at_ns,
        )

    def _should_publish_edge_mode(self) -> bool:
        return self.edge_publish_active and self._edge_mode_requested()

    def _log_edge_publish_state(self, state: str, *, force: bool = False) -> None:
        if not force and self.last_edge_publish_state_logged == state:
            return
        self.last_edge_publish_state_logged = state
        self.logger.info("JETSON EDGE PUBLISH STATE %s", state)

    def _ensure_edge_request_pending_keep_normal(self) -> None:
        if not self._edge_mode_requested() or self.edge_publish_active:
            return
        if self.edge_pending_keep_normal_logged:
            return
        self.edge_pending_keep_normal_logged = True
        self.edge_first_pair_log_pending = True
        self.logger.info("JETSON EDGE REQUEST pending_keep_normal")
        self.logger.info("JETSON EDGE MODE SWITCH publish=normal_pending")
        self._log_edge_publish_state("normal_pending")

    def _activate_edge_publish_mode(
        self,
        *,
        selected_left_sequence_id: int,
        selected_right_sequence_id: int,
        selected_frame_age_ms: int,
    ) -> bool:
        if not self._edge_mode_requested():
            self.edge_publish_active = False
            self.edge_pending_keep_normal_logged = False
            self.edge_first_pair_log_pending = False
            return False
        if self.edge_publish_active:
            return True

        self.edge_publish_active = True
        self.edge_pending_keep_normal_logged = False
        self.edge_first_pair_log_pending = False
        self.last_edge_publish_success_monotonic = time.monotonic()
        self.edge_hold_started_monotonic = None
        self.edge_hold_reason = None
        self.logger.info(
            "JETSON EDGE FIRST PAIR READY left_seq=%s right_seq=%s age_ms=%s",
            selected_left_sequence_id,
            selected_right_sequence_id,
            selected_frame_age_ms,
        )
        self.logger.info("JETSON EDGE MODE SWITCH publish=edge")
        self._log_edge_publish_state("edge", force=True)
        return True

    def _fallback_edge_publish_keep_normal(self, *, reason: str) -> None:
        if not self.edge_publish_active:
            self._ensure_edge_request_pending_keep_normal()
            return

        self.edge_publish_active = False
        self.edge_pending_keep_normal_logged = False
        self.edge_first_pair_log_pending = True
        self.edge_hold_started_monotonic = None
        self.edge_hold_reason = None
        self.logger.info("JETSON EDGE FALLBACK keep_normal reason=%s", reason)
        self._log_edge_publish_state("fallback_keep_normal", force=True)
        self._ensure_edge_request_pending_keep_normal()

    def _hold_edge_publish_active(self, *, reason: str) -> None:
        now = time.monotonic()
        if self.edge_hold_started_monotonic is None:
            self.edge_hold_started_monotonic = now
            self.edge_hold_reason = reason
            self._log_edge_publish_state("hold_edge", force=True)
            return

        if self.edge_hold_reason != reason:
            self.edge_hold_reason = reason
            self._log_edge_publish_state("hold_edge", force=True)

    def _maybe_log_edge_suppress(
        self,
        *,
        reason: str,
        selected_left_sequence_id: int,
        selected_right_sequence_id: int,
        selected_frame_age_ms: int,
    ) -> None:
        now = time.monotonic()
        if now - self.last_edge_suppress_log_monotonic < 1.0:
            return
        self.last_edge_suppress_log_monotonic = now
        held_for_ms = (
            0.0
            if self.edge_hold_started_monotonic is None
            else max(0.0, (now - self.edge_hold_started_monotonic) * 1000.0)
        )
        since_last_success_ms = (
            0.0
            if self.last_edge_publish_success_monotonic is None
            else max(0.0, (now - self.last_edge_publish_success_monotonic) * 1000.0)
        )
        self.logger.info(
            "JETSON EDGE SUPPRESS reason=%s left=%s right=%s age_ms=%s held_for_ms=%.0f since_last_success_ms=%.0f",
            reason,
            selected_left_sequence_id,
            selected_right_sequence_id,
            selected_frame_age_ms,
            held_for_ms,
            since_last_success_ms,
        )

    def _should_fallback_edge_publish(self) -> bool:
        if not self.edge_publish_active:
            return False
        if self.edge_hold_started_monotonic is None:
            return False
        return (
            time.monotonic() - self.edge_hold_started_monotonic
            >= PREVIEW_EDGE_PUBLISH_HOLD_SECONDS
        )

    def _reset_edge_hold_after_publish(self) -> None:
        self.last_edge_publish_success_monotonic = time.monotonic()
        self.edge_hold_started_monotonic = None
        self.edge_hold_reason = None
        self._log_edge_publish_state("edge")

    def _should_hold_edge_wait_status(self) -> bool:
        if not self.edge_publish_active:
            return False
        if self.edge_hold_started_monotonic is None:
            return False
        return not self._should_fallback_edge_publish()

    def _maybe_log_edge_first_pair_event(
        self, message: str, *args: Any, force: bool = False
    ) -> None:
        now = time.monotonic()
        if not force and (
            now - self.last_edge_first_pair_log_monotonic < 1.0
        ):
            return
        self.last_edge_first_pair_log_monotonic = now
        self.logger.info(message, *args)

    def _evaluate_edge_first_pair_candidate(
        self,
        *,
        selected_left_sequence_id: int,
        selected_right_sequence_id: int,
        latest_left_sequence_id: int,
        latest_right_sequence_id: int,
        selected_frame_age_ms: int,
    ) -> tuple[bool, str | None]:
        left_sequence_delta = max(
            0, latest_left_sequence_id - selected_left_sequence_id
        )
        right_sequence_delta = max(
            0, latest_right_sequence_id - selected_right_sequence_id
        )
        force_candidate_logs = self.edge_first_pair_log_pending
        self._maybe_log_edge_first_pair_event(
            "JETSON EDGE LEFT READY seq=%s latest=%s delta=%s age_ms=%s",
            selected_left_sequence_id,
            latest_left_sequence_id,
            left_sequence_delta,
            selected_frame_age_ms,
            force=force_candidate_logs,
        )
        self._maybe_log_edge_first_pair_event(
            "JETSON EDGE RIGHT READY seq=%s latest=%s delta=%s age_ms=%s",
            selected_right_sequence_id,
            latest_right_sequence_id,
            right_sequence_delta,
            selected_frame_age_ms,
            force=force_candidate_logs,
        )
        self._maybe_log_edge_first_pair_event(
            "JETSON EDGE PAIR CANDIDATE left=%s right=%s delta_left=%s delta_right=%s age_ms=%s",
            selected_left_sequence_id,
            selected_right_sequence_id,
            left_sequence_delta,
            right_sequence_delta,
            selected_frame_age_ms,
            force=force_candidate_logs,
        )
        self.edge_first_pair_log_pending = False
        if (
            left_sequence_delta > PREVIEW_EDGE_FIRST_PAIR_MAX_STALE_SEQUENCE_DELTA
            or right_sequence_delta > PREVIEW_EDGE_FIRST_PAIR_MAX_STALE_SEQUENCE_DELTA
        ):
            return (
                False,
                (
                    "stale_sequence_delta"
                    f" delta_left={left_sequence_delta}"
                    f" delta_right={right_sequence_delta}"
                ),
            )
        if selected_frame_age_ms > PREVIEW_EDGE_FIRST_PAIR_MAX_ACCEPTABLE_AGE_MS:
            return (
                False,
                f"stale_age age_ms={selected_frame_age_ms}",
            )
        return (True, None)

    def _apply_operator_state_to_camera_source(
        self,
        source: Any,
        state: PreviewOperatorState,
        *,
        brightness_exposure_compensation: float,
        analog_gain_range: str,
        digital_gain_range: str,
    ) -> None:
        source.set_property("exposurecompensation", brightness_exposure_compensation)
        source.set_property("gainrange", analog_gain_range)
        source.set_property("ispdigitalgainrange", digital_gain_range)
        source.set_property("ee-mode", NVARGUS_EDGE_ENHANCEMENT_OFF)
        source.set_property("ee-strength", -1.0)

    def _handle_snapshot_request(self) -> None:
        self.logger.info("JETSON SNAPSHOT RECEIVED has_latest_pair=%s", "yes" if self.latest_pair is not None else "no")
        if self._queue_snapshot_from_latest_pair():
            self._emit_status("live", "Jetson live snapshot queued.")
            return

        with self.pending_snapshot_lock:
            self.pending_snapshot_requests += 1
        self.logger.info(
            "Jetson live snapshot requested before a synchronized pair was ready; waiting for next frame."
        )
        self._emit_status("live", "Jetson live snapshot queued for the next frame.")

    def _queue_snapshot_from_latest_pair(self) -> bool:
        with self.pair_condition:
            latest_pair = self.latest_pair
        if latest_pair is None:
            return False

        self._queue_snapshot_task_from_pair(latest_pair)
        return True

    def _maybe_queue_pending_snapshot_requests(self, pair: _PairedPreviewFrame) -> None:
        with self.pending_snapshot_lock:
            request_count = self.pending_snapshot_requests
            self.pending_snapshot_requests = 0
        for _ in range(request_count):
            self._queue_snapshot_task_from_pair(pair)

    def _queue_snapshot_task_from_pair(self, pair: _PairedPreviewFrame) -> None:
        self.snapshot_save_queue.put(
            _SnapshotSaveTask(
                frame_id=pair.frame_id,
                timestamp_ms=int(time.time() * 1000),
                left_jpeg_bytes=memoryview(pair.left.jpeg_bytes).tobytes(),
                right_jpeg_bytes=memoryview(pair.right.jpeg_bytes).tobytes(),
            )
        )

    def _snapshot_saver_loop(self) -> None:
        snapshot_directory = Path.home() / SNAPSHOT_OUTPUT_DIRECTORY_NAME
        while True:
            try:
                task = self.snapshot_save_queue.get(timeout=PREVIEW_CONTROL_POLL_TIMEOUT_SECONDS)
            except queue.Empty:
                if self.stop_event.is_set():
                    return
                continue

            if task is None:
                return

            try:
                snapshot_directory.mkdir(parents=True, exist_ok=True)
                left_path = snapshot_directory / f"snapshot_{task.timestamp_ms}_L.jpg"
                right_path = snapshot_directory / f"snapshot_{task.timestamp_ms}_R.jpg"
                left_path.write_bytes(task.left_jpeg_bytes)
                right_path.write_bytes(task.right_jpeg_bytes)
                self.logger.info(
                    "JETSON SNAPSHOT SAVED frame_id=%s left=%s right=%s",
                    task.frame_id,
                    left_path,
                    right_path,
                )
            except Exception as error:
                self.logger.warning("Jetson live snapshot save failed: %s", error)

    def _build_publisher_command(self, left_fd: int, right_fd: int) -> list[str]:
        caps = (
            "video/x-raw(memory:NVMM),"
            f"width={self.preview_output_width},"
            f"height={self.preview_output_height},"
            f"framerate={self.config.camera.framerate_fraction}"
        )
        command = [
            self.config.runtime.gst_launch_binary,
            "-e",
        ]
        if self.single_eye_measurement_eye is not None:
            command.extend(
                self._build_single_eye_mirrored_publisher_command(
                    caps=caps,
                    left_fd=left_fd,
                    right_fd=right_fd,
                )
            )
            return command

        command.extend(
            self._build_dual_eye_publisher_command(
                caps=caps,
                left_fd=left_fd,
                right_fd=right_fd,
            )
        )
        return command

    def _build_dual_eye_publisher_command(
        self,
        *,
        caps: str,
        left_fd: int,
        right_fd: int,
    ) -> list[str]:
        return [
            "nvarguscamerasrc",
            f"sensor-id={self.config.camera.left_sensor_id}",
            "!",
            caps,
            "!",
            *self._build_preview_encoder_prefix(),
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            self.preview_pipeline_variant.encoder_name,
            f"quality={self.preview_jpeg_quality}",
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            "fdsink",
            f"fd={left_fd}",
            "sync=false",
            "async=false",
            "nvarguscamerasrc",
            f"sensor-id={self.config.camera.right_sensor_id}",
            "!",
            caps,
            "!",
            *self._build_preview_encoder_prefix(),
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            self.preview_pipeline_variant.encoder_name,
            f"quality={self.preview_jpeg_quality}",
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            "fdsink",
            f"fd={right_fd}",
            "sync=false",
            "async=false",
        ]

    def _build_single_eye_mirrored_publisher_command(
        self,
        *,
        caps: str,
        left_fd: int,
        right_fd: int,
    ) -> list[str]:
        sensor_id = self._resolve_single_eye_measurement_sensor_id()
        return [
            "nvarguscamerasrc",
            f"sensor-id={sensor_id}",
            "!",
            caps,
            "!",
            *self._build_preview_encoder_prefix(),
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            self.preview_pipeline_variant.encoder_name,
            f"quality={self.preview_jpeg_quality}",
            "!",
            "tee",
            f"name={PREVIEW_SINGLE_EYE_TEE_NAME}",
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            "fdsink",
            f"fd={left_fd}",
            "sync=false",
            "async=false",
            f"{PREVIEW_SINGLE_EYE_TEE_NAME}.",
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            "fdsink",
            f"fd={right_fd}",
            "sync=false",
            "async=false",
        ]

    def _build_preview_encoder_prefix(self) -> list[str]:
        if self.preview_pipeline_variant.bypass_nvvidconv:
            return [
                "capsfilter",
                f"caps={self.preview_pipeline_variant.caps}",
            ]

        return [
            "nvvidconv",
            f"flip-method={self.config.camera.flip_method}",
            "!",
            self.preview_pipeline_variant.caps,
        ]

    def _resolve_single_eye_measurement_sensor_id(self) -> int:
        if self.single_eye_measurement_eye == PREVIEW_SINGLE_EYE_LEFT:
            return self.config.camera.left_sensor_id
        if self.single_eye_measurement_eye == PREVIEW_SINGLE_EYE_RIGHT:
            return self.config.camera.right_sensor_id
        raise RuntimeError("Single-eye measurement sensor requested without a valid eye.")

    def _read_eye_stream(self, eye: str, stream_fd: int | None) -> None:
        if stream_fd is None:
            self._set_fatal_error(f"{eye} preview stream file descriptor is unavailable.")
            return

        parser = _JpegStreamParser()
        try:
            with os.fdopen(stream_fd, "rb", buffering=0) as stream_handle:
                while not self.stop_event.is_set():
                    chunk = stream_handle.read(65536)
                    read_completed_at_ns = time.monotonic_ns()
                    if not chunk:
                        if self.stop_event.is_set():
                            return
                        self._set_fatal_error(f"{eye} preview stream closed unexpectedly.")
                        return

                    for jpeg_bytes in parser.feed(chunk):
                        self._record_captured_camera_frame(
                            eye,
                            jpeg_bytes,
                            image_width=self.preview_output_width,
                            image_height=self.preview_output_height,
                            read_completed_at_ns=read_completed_at_ns,
                            parsed_at_ns=time.monotonic_ns(),
                        )
        except Exception as error:
            if not self.stop_event.is_set():
                self._set_fatal_error(f"{eye} preview reader failed: {error}")

    def _read_eye_appsink(self, eye: str, appsink: Any | None) -> None:
        if appsink is None or self.gst is None:
            self._set_fatal_error(f"{eye} preview appsink is unavailable.")
            return

        try:
            while not self.stop_event.is_set():
                sample = appsink.emit(
                    "try-pull-sample",
                    int(PREVIEW_APPSINK_PULL_TIMEOUT_SECONDS * 1_000_000_000),
                )
                if sample is None:
                    continue
                buffer = sample.get_buffer()
                if buffer is None:
                    continue
                mapped_successfully, map_info = buffer.map(self.gst.MapFlags.READ)
                if not mapped_successfully:
                    raise RuntimeError("Could not map preview appsink buffer for reading.")
                try:
                    jpeg_bytes = bytes(map_info.data)
                finally:
                    buffer.unmap(map_info)
                read_completed_at_ns = time.monotonic_ns()
                capture_pts_ms, capture_pts_source = (
                    self._resolve_buffer_capture_pts_debug_metadata(buffer)
                )
                self._record_captured_camera_frame(
                    eye,
                    jpeg_bytes,
                    image_width=self.preview_output_width,
                    image_height=self.preview_output_height,
                    read_completed_at_ns=read_completed_at_ns,
                    parsed_at_ns=time.monotonic_ns(),
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                )
        except Exception as error:
            if not self.stop_event.is_set():
                self._set_fatal_error(f"{eye} preview appsink reader failed: {error}")

    def _record_captured_camera_frame(
        self,
        eye: str,
        jpeg_bytes: bytes,
        *,
        image_width: int,
        image_height: int,
        read_completed_at_ns: int | None = None,
        parsed_at_ns: int | None = None,
        capture_pts_ms: int | None = None,
        capture_pts_source: str | None = None,
    ) -> None:
        received_at_ms = int(time.time() * 1000)
        recorded_at_ns = time.monotonic_ns()
        camera_frame: _EyeFrame
        with self.edge_input_condition:
            if eye == "left":
                self.left_camera_frame_sequence_id += 1
                camera_frame = _EyeFrame(
                    eye="left",
                    sequence_id=self.left_camera_frame_sequence_id,
                    received_at_ms=received_at_ms,
                    jpeg_bytes=jpeg_bytes,
                    image_width=image_width,
                    image_height=image_height,
                    source_kind="camera_jpeg",
                    read_completed_at_ns=read_completed_at_ns,
                    parsed_at_ns=parsed_at_ns,
                    recorded_at_ns=recorded_at_ns,
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                )
                self.latest_left_camera_frame = camera_frame
            else:
                self.right_camera_frame_sequence_id += 1
                camera_frame = _EyeFrame(
                    eye="right",
                    sequence_id=self.right_camera_frame_sequence_id,
                    received_at_ms=received_at_ms,
                    jpeg_bytes=jpeg_bytes,
                    image_width=image_width,
                    image_height=image_height,
                    source_kind="camera_jpeg",
                    read_completed_at_ns=read_completed_at_ns,
                    parsed_at_ns=parsed_at_ns,
                    recorded_at_ns=recorded_at_ns,
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                )
                self.latest_right_camera_frame = camera_frame
            self.edge_input_condition.notify_all()

        self._record_eye_frame(
            eye,
            jpeg_bytes,
            image_width=image_width,
            image_height=image_height,
            source_kind="camera_jpeg",
            received_at_ms=received_at_ms,
            read_completed_at_ns=read_completed_at_ns,
            parsed_at_ns=parsed_at_ns,
            capture_pts_ms=capture_pts_ms,
            capture_pts_source=capture_pts_source,
        )

    def _read_edge_input_appsink(self, eye: str, appsink: Any | None) -> None:
        if appsink is None or self.gst is None:
            return

        try:
            while not self.stop_event.is_set():
                sample = appsink.emit(
                    "try-pull-sample",
                    int(PREVIEW_APPSINK_PULL_TIMEOUT_SECONDS * 1_000_000_000),
                )
                if sample is None:
                    continue
                buffer = sample.get_buffer()
                if buffer is None:
                    continue
                mapped_successfully, map_info = buffer.map(self.gst.MapFlags.READ)
                if not mapped_successfully:
                    raise RuntimeError("Could not map edge worker appsink buffer for reading.")
                try:
                    gray_bytes = bytes(map_info.data)
                finally:
                    buffer.unmap(map_info)
                capture_pts_ms, capture_pts_source = (
                    self._resolve_buffer_capture_pts_debug_metadata(buffer)
                )
                self._record_edge_input_frame(
                    eye,
                    gray_bytes,
                    image_width=PREVIEW_EDGE_WORKER_WIDTH,
                    image_height=PREVIEW_EDGE_WORKER_HEIGHT,
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                )
        except Exception as error:
            if not self.stop_event.is_set():
                self._set_fatal_error(f"{eye} preview edge input reader failed: {error}")

    def _read_single_edge_input_appsink(self, appsink: Any | None) -> None:
        if appsink is None or self.gst is None:
            return

        try:
            while not self.stop_event.is_set():
                sample = appsink.emit(
                    "try-pull-sample",
                    int(PREVIEW_APPSINK_PULL_TIMEOUT_SECONDS * 1_000_000_000),
                )
                if sample is None:
                    continue
                buffer = sample.get_buffer()
                if buffer is None:
                    continue
                mapped_successfully, map_info = buffer.map(self.gst.MapFlags.READ)
                if not mapped_successfully:
                    raise RuntimeError(
                        "Could not map single-eye edge worker appsink buffer for reading."
                    )
                try:
                    gray_bytes = bytes(map_info.data)
                finally:
                    buffer.unmap(map_info)
                capture_pts_ms, capture_pts_source = (
                    self._resolve_buffer_capture_pts_debug_metadata(buffer)
                )
                received_at_ms = int(time.time() * 1000)
                self._record_edge_input_frame(
                    "left",
                    gray_bytes,
                    image_width=PREVIEW_EDGE_WORKER_WIDTH,
                    image_height=PREVIEW_EDGE_WORKER_HEIGHT,
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                    received_at_ms=received_at_ms,
                )
                self._record_edge_input_frame(
                    "right",
                    gray_bytes,
                    image_width=PREVIEW_EDGE_WORKER_WIDTH,
                    image_height=PREVIEW_EDGE_WORKER_HEIGHT,
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                    received_at_ms=received_at_ms,
                )
        except Exception as error:
            if not self.stop_event.is_set():
                self._set_fatal_error(f"single-eye preview edge input reader failed: {error}")

    def _record_eye_frame(
        self,
        eye: str,
        jpeg_bytes: bytes,
        *,
        image_width: int,
        image_height: int,
        source_kind: str = "camera_jpeg",
        received_at_ms: int | None = None,
        read_completed_at_ns: int | None = None,
        parsed_at_ns: int | None = None,
        capture_pts_ms: int | None = None,
        capture_pts_source: str | None = None,
    ) -> None:
        resolved_received_at_ms = (
            int(time.time() * 1000) if received_at_ms is None else received_at_ms
        )
        recorded_at_ns = time.monotonic_ns()
        eye_frame: _EyeFrame
        with self.eye_condition:
            if eye == "left":
                self.left_sequence_id += 1
                eye_frame = _EyeFrame(
                    eye="left",
                    sequence_id=self.left_sequence_id,
                    received_at_ms=resolved_received_at_ms,
                    jpeg_bytes=jpeg_bytes,
                    image_width=image_width,
                    image_height=image_height,
                    source_kind=source_kind,
                    read_completed_at_ns=read_completed_at_ns,
                    parsed_at_ns=parsed_at_ns,
                    recorded_at_ns=recorded_at_ns,
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                )
                self.latest_left_frame = eye_frame
            else:
                self.right_sequence_id += 1
                eye_frame = _EyeFrame(
                    eye="right",
                    sequence_id=self.right_sequence_id,
                    received_at_ms=resolved_received_at_ms,
                    jpeg_bytes=jpeg_bytes,
                    image_width=image_width,
                    image_height=image_height,
                    source_kind=source_kind,
                    read_completed_at_ns=read_completed_at_ns,
                    parsed_at_ns=parsed_at_ns,
                    recorded_at_ns=recorded_at_ns,
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                )
                self.latest_right_frame = eye_frame
            self.eye_condition.notify_all()
        self._log_camera_stream_start(
            source_kind=source_kind,
            eye=eye,
            image_width=image_width,
            image_height=image_height,
        )
        if self.stage_probe is not None:
            self.stage_probe.record_eye_frame(eye_frame)

    def _record_edge_input_frame(
        self,
        eye: str,
        gray_bytes: bytes,
        *,
        image_width: int,
        image_height: int,
        capture_pts_ms: int | None = None,
        capture_pts_source: str | None = None,
        received_at_ms: int | None = None,
    ) -> None:
        return

    def _process_edge_frames_loop(self) -> None:
        while not self.stop_event.is_set():
            with self.edge_input_condition:
                edge_ready = self.edge_input_condition.wait_for(
                    lambda: self.stop_event.is_set()
                    or self.fatal_error_message is not None
                    or (
                        self.operator_state_store.snapshot().mode == OPERATOR_MODE_EDGE_DETECT
                        and self.latest_left_camera_frame is not None
                        and self.latest_right_camera_frame is not None
                        and (
                            self.left_camera_frame_sequence_id
                            > self.last_consumed_left_camera_frame_sequence_id
                        )
                        and (
                            self.right_camera_frame_sequence_id
                            > self.last_consumed_right_camera_frame_sequence_id
                        )
                    ),
                    timeout=0.25,
                )
                if self.stop_event.is_set() or self.fatal_error_message is not None:
                    return
                if not edge_ready:
                    continue

                left_input = self.latest_left_camera_frame
                right_input = self.latest_right_camera_frame
                if left_input is None or right_input is None:
                    continue

                selected_left_sequence_id = left_input.sequence_id
                selected_right_sequence_id = right_input.sequence_id
                selected_frame_timestamp_ms = max(
                    left_input.received_at_ms, right_input.received_at_ms
                )
                skipped_left = max(
                    0,
                    selected_left_sequence_id
                    - self.last_consumed_left_camera_frame_sequence_id
                    - 1,
                )
                skipped_right = max(
                    0,
                    selected_right_sequence_id
                    - self.last_consumed_right_camera_frame_sequence_id
                    - 1,
                )
                self.last_consumed_left_camera_frame_sequence_id = (
                    selected_left_sequence_id
                )
                self.last_consumed_right_camera_frame_sequence_id = (
                    selected_right_sequence_id
                )

            if skipped_left > 0 or skipped_right > 0:
                self._maybe_log_edge_worker_skip(
                    reason="stale_before_process",
                    stage="input_select",
                    selected_left_sequence_id=selected_left_sequence_id,
                    selected_right_sequence_id=selected_right_sequence_id,
                    latest_left_sequence_id=selected_left_sequence_id,
                    latest_right_sequence_id=selected_right_sequence_id,
                    skipped_left=skipped_left,
                    skipped_right=skipped_right,
                    selected_frame_timestamp_ms=selected_frame_timestamp_ms,
                )

            state = self.operator_state_store.snapshot()
            if state.mode != OPERATOR_MODE_EDGE_DETECT:
                continue
            threshold_settings = _resolve_edge_threshold_settings(state.edge_threshold)
            overlay_scope = self.edge_overlay_scope
            render_left_overlay = overlay_scope in {
                PREVIEW_EDGE_OVERLAY_SCOPE_STEREO,
                PREVIEW_EDGE_OVERLAY_SCOPE_LEFT_ONLY,
            }
            render_right_overlay = overlay_scope in {
                PREVIEW_EDGE_OVERLAY_SCOPE_STEREO,
                PREVIEW_EDGE_OVERLAY_SCOPE_RIGHT_ONLY,
            }

            try:
                if self.edge_worker_log_pending:
                    self.logger.info(
                        "JETSON EDGE SIDECAR INPUT size=%sx%s",
                        left_input.image_width,
                        left_input.image_height,
                    )
                    self.logger.info(
                        "JETSON EDGE SIDECAR BACKEND %s",
                        self.edge_worker_backend.backend_name,
                    )
                left_jpeg_bytes: bytes | None = None
                left_width = 0
                left_height = 0
                left_timing: _EdgeHotpathTiming | None = None
                if render_left_overlay:
                    (
                        left_jpeg_bytes,
                        left_width,
                        left_height,
                        left_timing,
                    ) = self._render_edge_composite_frame(
                        left_input,
                        threshold_settings=threshold_settings,
                    )
                    (
                        should_skip_after_left,
                        latest_left_sequence_id,
                        latest_right_sequence_id,
                        selected_frame_age_ms,
                    ) = self._should_skip_edge_publish(
                        selected_left_sequence_id=selected_left_sequence_id,
                        selected_right_sequence_id=selected_right_sequence_id,
                        selected_frame_timestamp_ms=selected_frame_timestamp_ms,
                        require_left=render_left_overlay,
                        require_right=render_right_overlay,
                    )
                    if should_skip_after_left:
                        self._maybe_log_edge_hotpath(
                            left_timing,
                            log_forced=self.edge_worker_log_pending,
                        )
                        self._maybe_log_edge_worker_skip(
                            reason="stale_after_process",
                            stage="left_eye_render",
                            selected_left_sequence_id=selected_left_sequence_id,
                            selected_right_sequence_id=selected_right_sequence_id,
                            latest_left_sequence_id=latest_left_sequence_id,
                            latest_right_sequence_id=latest_right_sequence_id,
                            skipped_left=0,
                            skipped_right=0,
                            selected_frame_timestamp_ms=selected_frame_timestamp_ms,
                            selected_frame_age_ms=selected_frame_age_ms,
                        )
                        continue

                right_jpeg_bytes: bytes | None = None
                right_width = 0
                right_height = 0
                right_timing: _EdgeHotpathTiming | None = None
                if render_right_overlay:
                    if (
                        self.single_eye_measurement_eye is not None
                        and render_left_overlay
                        and left_jpeg_bytes is not None
                        and left_timing is not None
                    ):
                        right_jpeg_bytes = left_jpeg_bytes
                        right_width = left_width
                        right_height = left_height
                        right_timing = left_timing
                    else:
                        (
                            right_jpeg_bytes,
                            right_width,
                            right_height,
                            right_timing,
                        ) = self._render_edge_composite_frame(
                            right_input,
                            threshold_settings=threshold_settings,
                        )
                (
                    should_skip_publish,
                    latest_left_sequence_id,
                    latest_right_sequence_id,
                    selected_frame_age_ms,
                ) = self._should_skip_edge_publish(
                    selected_left_sequence_id=selected_left_sequence_id,
                    selected_right_sequence_id=selected_right_sequence_id,
                    selected_frame_timestamp_ms=selected_frame_timestamp_ms,
                    require_left=render_left_overlay,
                    require_right=render_right_overlay,
                )
                if should_skip_publish:
                    skip_timing = (
                        _merge_edge_hotpath_timings(left_timing, right_timing)
                        if left_timing is not None and right_timing is not None
                        else (left_timing if left_timing is not None else right_timing)
                    )
                    if skip_timing is not None:
                        self._maybe_log_edge_hotpath(
                            skip_timing,
                            log_forced=self.edge_worker_log_pending,
                        )
                    self._maybe_log_edge_worker_skip(
                        reason="stale_after_process",
                        stage="stereo_render_complete",
                        selected_left_sequence_id=selected_left_sequence_id,
                        selected_right_sequence_id=selected_right_sequence_id,
                        latest_left_sequence_id=latest_left_sequence_id,
                        latest_right_sequence_id=latest_right_sequence_id,
                        skipped_left=0,
                        skipped_right=0,
                        selected_frame_timestamp_ms=selected_frame_timestamp_ms,
                        selected_frame_age_ms=selected_frame_age_ms,
                    )
                    continue
                if (
                    render_left_overlay
                    and render_right_overlay
                    and left_jpeg_bytes is not None
                    and right_jpeg_bytes is not None
                ):
                    self._update_latest_edge_overlay_pair(
                        left_source_camera_sequence_id=left_input.sequence_id,
                        left_source_camera_received_at_ms=left_input.received_at_ms,
                        left_jpeg_bytes=left_jpeg_bytes,
                        left_image_width=left_width,
                        left_image_height=left_height,
                        right_source_camera_sequence_id=right_input.sequence_id,
                        right_source_camera_received_at_ms=right_input.received_at_ms,
                        right_jpeg_bytes=right_jpeg_bytes,
                        right_image_width=right_width,
                        right_image_height=right_height,
                    )
                elif render_left_overlay and left_jpeg_bytes is not None:
                    self._update_latest_edge_overlay_eye(
                        eye="left",
                        source_camera_sequence_id=left_input.sequence_id,
                        source_camera_received_at_ms=left_input.received_at_ms,
                        jpeg_bytes=left_jpeg_bytes,
                        image_width=left_width,
                        image_height=left_height,
                    )
                elif render_right_overlay and right_jpeg_bytes is not None:
                    self._update_latest_edge_overlay_eye(
                        eye="right",
                        source_camera_sequence_id=right_input.sequence_id,
                        source_camera_received_at_ms=right_input.received_at_ms,
                        jpeg_bytes=right_jpeg_bytes,
                        image_width=right_width,
                        image_height=right_height,
                    )
                self._maybe_log_edge_mask_update(
                    left_sequence_id=left_input.sequence_id,
                    right_sequence_id=right_input.sequence_id,
                )
                merged_timing = (
                    _merge_edge_hotpath_timings(left_timing, right_timing)
                    if left_timing is not None and right_timing is not None
                    else (left_timing if left_timing is not None else right_timing)
                )
                if merged_timing is None:
                    continue
                self._maybe_log_edge_hotpath(
                    merged_timing,
                    log_forced=self.edge_worker_log_pending,
                )
                if self.edge_worker_log_pending:
                    self.logger.info(
                        "JETSON EDGE COMPOSITE OUTPUT size=%sx%s backend=%s left_seq=%s right_seq=%s",
                        left_width if left_width > 0 else right_width,
                        left_height if left_height > 0 else right_height,
                        self.edge_worker_backend.backend_name,
                        left_input.sequence_id if render_left_overlay else "-",
                        right_input.sequence_id if render_right_overlay else "-",
                    )
                    self.edge_worker_log_pending = False
            except Exception as error:
                self.logger.warning("Jetson edge sidecar render failed: %s", error)

    def _render_edge_composite_frame(
        self,
        frame: _EyeFrame,
        *,
        threshold_settings: _EdgeThresholdSettings,
    ) -> tuple[bytes, int, int, _EdgeHotpathTiming]:
        render_started_at_ns = time.monotonic_ns()
        base_bgr = cv2.imdecode(
            np.frombuffer(frame.jpeg_bytes, dtype=np.uint8),
            cv2.IMREAD_COLOR,
        )
        decode_completed_at_ns = time.monotonic_ns()
        if base_bgr is None:
            raise RuntimeError("could not decode captured base JPEG for edge compositing")

        edge_mask = self._render_edge_mask(
            eye=frame.eye,
            base_bgr=base_bgr,
            threshold_settings=threshold_settings,
        )
        canny_completed_at_ns = time.monotonic_ns()
        composite_bgr = _composite_edge_overlay(base_bgr=base_bgr, edge_mask=edge_mask)
        composite_completed_at_ns = time.monotonic_ns()
        encoded_successfully, encoded_buffer = cv2.imencode(
            ".jpg",
            composite_bgr,
            [
                int(cv2.IMWRITE_JPEG_QUALITY),
                int(
                    min(
                        self.preview_jpeg_quality,
                        PREVIEW_EDGE_WORKER_JPEG_QUALITY,
                    )
                ),
            ],
        )
        encode_completed_at_ns = time.monotonic_ns()
        if not encoded_successfully:
            raise RuntimeError("could not JPEG-encode the edge composite output")
        return (
            encoded_buffer.tobytes(),
            int(composite_bgr.shape[1]),
            int(composite_bgr.shape[0]),
            _EdgeHotpathTiming(
                decode_ms=(decode_completed_at_ns - render_started_at_ns) / 1_000_000.0,
                canny_ms=(canny_completed_at_ns - decode_completed_at_ns) / 1_000_000.0,
                composite_ms=(
                    composite_completed_at_ns - canny_completed_at_ns
                )
                / 1_000_000.0,
                encode_ms=(encode_completed_at_ns - composite_completed_at_ns)
                / 1_000_000.0,
                total_ms=(encode_completed_at_ns - render_started_at_ns)
                / 1_000_000.0,
            ),
        )

    def _render_edge_mask(
        self,
        *,
        eye: str,
        base_bgr: np.ndarray,
        threshold_settings: _EdgeThresholdSettings,
    ) -> np.ndarray:
        gray_image = cv2.cvtColor(base_bgr, cv2.COLOR_BGR2GRAY)
        small_gray = cv2.resize(
            gray_image,
            (PREVIEW_EDGE_WORKER_WIDTH, PREVIEW_EDGE_WORKER_HEIGHT),
            interpolation=cv2.INTER_AREA,
        )
        small_gray = cv2.GaussianBlur(small_gray, (3, 3), 0)
        try:
            edge_image = self.edge_worker_backend.render_edges(
                small_gray,
                threshold_settings=threshold_settings,
            )
        except Exception as error:
            if self.edge_worker_backend.backend_name == "opencv_cpu":
                raise
            self.logger.warning(
                "Jetson edge sidecar backend failed: backend=%s error=%s; falling back to opencv_cpu",
                self.edge_worker_backend.backend_name,
                error,
            )
            self.edge_worker_backend = _OpenCvEdgeContourRenderer()
            self.edge_worker_log_pending = True
            edge_image = self.edge_worker_backend.render_edges(
                small_gray,
                threshold_settings=threshold_settings,
            )
        edge_image = self._stabilize_edge_mask(eye=eye, edge_mask_small=edge_image)
        edge_mask = cv2.resize(
            edge_image,
            (base_bgr.shape[1], base_bgr.shape[0]),
            interpolation=cv2.INTER_LINEAR,
        )
        _, edge_mask = cv2.threshold(
            edge_mask,
            PREVIEW_EDGE_COMPOSITE_MASK_THRESHOLD,
            255,
            cv2.THRESH_BINARY,
        )
        return edge_mask

    def _should_skip_edge_publish(
        self,
        *,
        selected_left_sequence_id: int,
        selected_right_sequence_id: int,
        selected_frame_timestamp_ms: int,
        require_left: bool = True,
        require_right: bool = True,
    ) -> tuple[bool, int, int, int]:
        with self.edge_input_condition:
            latest_left_sequence_id = (
                0
                if self.latest_left_camera_frame is None
                else self.latest_left_camera_frame.sequence_id
            )
            latest_right_sequence_id = (
                0
                if self.latest_right_camera_frame is None
                else self.latest_right_camera_frame.sequence_id
            )

        left_sequence_delta = max(
            0, latest_left_sequence_id - selected_left_sequence_id
        )
        right_sequence_delta = max(
            0, latest_right_sequence_id - selected_right_sequence_id
        )
        selected_frame_age_ms = max(
            0, int(time.time() * 1000) - selected_frame_timestamp_ms
        )
        should_skip = (
            (
                require_left
                and left_sequence_delta > PREVIEW_EDGE_WORKER_MAX_STALE_SEQUENCE_DELTA
            )
            or (
                require_right
                and right_sequence_delta > PREVIEW_EDGE_WORKER_MAX_STALE_SEQUENCE_DELTA
            )
            or selected_frame_age_ms > PREVIEW_EDGE_WORKER_MAX_ACCEPTABLE_AGE_MS
        )
        return (
            should_skip,
            latest_left_sequence_id,
            latest_right_sequence_id,
            selected_frame_age_ms,
        )

    def _maybe_log_edge_worker_skip(
        self,
        *,
        reason: str,
        stage: str,
        selected_left_sequence_id: int,
        selected_right_sequence_id: int,
        latest_left_sequence_id: int,
        latest_right_sequence_id: int,
        skipped_left: int,
        skipped_right: int,
        selected_frame_timestamp_ms: int,
        selected_frame_age_ms: int | None = None,
    ) -> None:
        left_sequence_delta = max(
            0, latest_left_sequence_id - selected_left_sequence_id
        )
        right_sequence_delta = max(
            0, latest_right_sequence_id - selected_right_sequence_id
        )
        if (
            skipped_left <= 0
            and skipped_right <= 0
            and left_sequence_delta <= 0
            and right_sequence_delta <= 0
            and selected_frame_age_ms is None
        ):
            return

        now = time.monotonic()
        if now - self.last_edge_worker_skip_log_monotonic < 1.0:
            return
        self.last_edge_worker_skip_log_monotonic = now
        if selected_frame_age_ms is None:
            selected_frame_age_ms = max(
                0, int(time.time() * 1000) - selected_frame_timestamp_ms
            )
        self.logger.info(
            "JETSON EDGE WORKER SKIP %s stage=%s selected_left=%s latest_left=%s selected_right=%s latest_right=%s delta_left=%s delta_right=%s dropped_left=%s dropped_right=%s age_ms=%s",
            reason,
            stage,
            selected_left_sequence_id,
            latest_left_sequence_id,
            selected_right_sequence_id,
            latest_right_sequence_id,
            left_sequence_delta,
            right_sequence_delta,
            skipped_left,
            skipped_right,
            selected_frame_age_ms,
        )

    def _maybe_log_edge_hotpath(
        self, timing: _EdgeHotpathTiming, *, log_forced: bool = False
    ) -> None:
        now = time.monotonic()
        if not log_forced and (
            now - self.last_edge_hotpath_log_monotonic < 1.0
        ):
            return
        self.last_edge_hotpath_log_monotonic = now
        self.logger.info(
            "JETSON EDGE HOTPATH decode_ms=%.2f canny_ms=%.2f composite_ms=%.2f encode_ms=%.2f total_ms=%.2f worker_size=%sx%s backend=%s",
            timing.decode_ms,
            timing.canny_ms,
            timing.composite_ms,
            timing.encode_ms,
            timing.total_ms,
            PREVIEW_EDGE_WORKER_WIDTH,
            PREVIEW_EDGE_WORKER_HEIGHT,
            self.edge_worker_backend.backend_name,
        )

    def _stabilize_edge_mask(
        self, *, eye: str, edge_mask_small: np.ndarray
    ) -> np.ndarray:
        if PREVIEW_EDGE_TEMPORAL_CLOSE_KERNEL_SIZE > 1:
            close_kernel = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE,
                (
                    PREVIEW_EDGE_TEMPORAL_CLOSE_KERNEL_SIZE,
                    PREVIEW_EDGE_TEMPORAL_CLOSE_KERNEL_SIZE,
                ),
            )
            edge_mask_small = cv2.morphologyEx(
                edge_mask_small,
                cv2.MORPH_CLOSE,
                close_kernel,
            )

        previous_mask = (
            self.previous_left_edge_mask_small
            if eye == "left"
            else self.previous_right_edge_mask_small
        )
        if previous_mask is not None and previous_mask.shape == edge_mask_small.shape:
            decayed_previous_mask = cv2.convertScaleAbs(
                previous_mask,
                alpha=PREVIEW_EDGE_TEMPORAL_DECAY_ALPHA,
                beta=0,
            )
            stabilized_mask = cv2.max(edge_mask_small, decayed_previous_mask)
            if self.edge_temporal_log_pending:
                self.logger.info(
                    "JETSON EDGE STABILIZED mask eye=%s mode=%s decay_alpha=%.2f close_kernel=%s",
                    eye,
                    PREVIEW_EDGE_TEMPORAL_MODE,
                    PREVIEW_EDGE_TEMPORAL_DECAY_ALPHA,
                    PREVIEW_EDGE_TEMPORAL_CLOSE_KERNEL_SIZE,
                )
                self.edge_temporal_log_pending = False
        else:
            stabilized_mask = edge_mask_small

        if eye == "left":
            self.previous_left_edge_mask_small = stabilized_mask.copy()
        else:
            self.previous_right_edge_mask_small = stabilized_mask.copy()
        return stabilized_mask

    def _pair_frames_loop(self) -> None:
        while not self.stop_event.is_set():
            with self.eye_condition:
                paired_ready = self.eye_condition.wait_for(
                    lambda: self.stop_event.is_set()
                    or self.fatal_error_message is not None
                    or self._latest_published_pair_ready(),
                    timeout=0.5,
                )
                if self.stop_event.is_set() or self.fatal_error_message is not None:
                    return
                if not paired_ready:
                    continue

                left_frame = self.latest_left_frame
                right_frame = self.latest_right_frame
                self.last_paired_left_sequence_id = self.left_sequence_id
                self.last_paired_right_sequence_id = self.right_sequence_id

            if left_frame is None or right_frame is None:
                continue

            self.next_frame_id += 1
            formed_at_ns = time.monotonic_ns()
            paired_frame = _PairedPreviewFrame(
                frame_id=self.next_frame_id,
                timestamp_ms=max(left_frame.received_at_ms, right_frame.received_at_ms),
                left=left_frame,
                right=right_frame,
                formed_at_ns=formed_at_ns,
            )
            with self.pair_condition:
                self.latest_pair = paired_frame
                self.latest_pair_version += 1
                self.last_pair_received_monotonic = time.monotonic()
                self.pair_condition.notify_all()
            if self.stage_probe is not None:
                self.stage_probe.record_pair(paired_frame)

    def _latest_published_pair_ready(self) -> bool:
        if self.latest_left_frame is None or self.latest_right_frame is None:
            return False
        if self.left_sequence_id <= self.last_paired_left_sequence_id:
            return False
        if self.right_sequence_id <= self.last_paired_right_sequence_id:
            return False
        if self.latest_left_frame.source_kind != self.latest_right_frame.source_kind:
            return False
        return self.latest_left_frame.source_kind == "camera_jpeg"

    def _emit_frames_loop(self) -> None:
        next_emit_deadline = time.monotonic()
        while not self.stop_event.is_set():
            pair_to_emit: _PairedPreviewFrame | None = None
            pair_version = self.last_emitted_pair_version
            previous_emitted_pair_version = self.last_emitted_pair_version
            previous_emitted_frame_id = self.last_emitted_frame_id
            emit_deadline_ns: int | None = None
            now_monotonic = time.monotonic()

            with self.pair_condition:
                timeout_seconds = max(
                    PREVIEW_EMITTER_MIN_WAIT_SECONDS,
                    next_emit_deadline - now_monotonic,
                )
                self.pair_condition.wait(timeout=timeout_seconds)
                if self.stop_event.is_set():
                    return

                now_monotonic = time.monotonic()
                if (
                    self.latest_pair is not None
                    and self.latest_pair_version > self.last_emitted_pair_version
                    and now_monotonic >= next_emit_deadline
                ):
                    pair_to_emit = self.latest_pair
                    pair_version = self.latest_pair_version
                    emit_deadline_ns = int(next_emit_deadline * 1_000_000_000)

                last_pair_age_seconds = (
                    None
                    if self.last_pair_received_monotonic is None
                    else now_monotonic - self.last_pair_received_monotonic
                )

            if pair_to_emit is not None:
                emit_timing = self._emit_frame(pair_to_emit)
                self.last_emitted_pair_version = pair_version
                self.last_emitted_frame_id = pair_to_emit.frame_id
                self.frames_emitted += 1
                status_emit_started_at_ns = time.monotonic_ns()
                self._emit_status(
                    "live",
                    (
                        "Jetson preview publisher live. "
                        f"frame_id={pair_to_emit.frame_id} "
                        f"profile={self.config.active_profile.name}"
                    ),
                )
                loop_completed_at_ns = time.monotonic_ns()
                if self.stage_probe is not None:
                    self.stage_probe.record_emit(
                        pair=pair_to_emit,
                        emit_timing=emit_timing,
                        selected_pair_version=pair_version,
                        previous_emitted_pair_version=previous_emitted_pair_version,
                        previous_emitted_frame_id=previous_emitted_frame_id,
                        emit_started_after_deadline_ns=(
                            None
                            if emit_deadline_ns is None
                            else max(0, emit_timing.emit_started_at_ns - emit_deadline_ns)
                        ),
                        status_transport_write_duration_ns=(
                            loop_completed_at_ns - status_emit_started_at_ns
                        ),
                        loop_completed_at_ns=loop_completed_at_ns,
                    )
                next_emit_deadline += self.publish_interval_seconds
                current_monotonic = time.monotonic()
                if next_emit_deadline < (
                    current_monotonic - self.publish_interval_seconds
                ):
                    next_emit_deadline = current_monotonic
                continue

            if (
                self.last_pair_received_monotonic is not None
                and last_pair_age_seconds is not None
                and last_pair_age_seconds >= self.stall_threshold_seconds
            ):
                if self._should_hold_edge_wait_status():
                    self._log_edge_publish_state("hold_edge")
                    continue
                self._emit_status(
                    "degraded",
                    (
                        "Jetson preview publisher is waiting for a fresh synchronized frame pair. "
                        f"age_ms={int(last_pair_age_seconds * 1000)}"
                    ),
                )

    def _emit_frame(self, pair: _PairedPreviewFrame) -> _PreviewFrameEmitTiming:
        emit_started_at_ns = time.monotonic_ns()
        output_pair = self._resolve_edge_output_pair(pair)
        self._maybe_queue_pending_snapshot_requests(output_pair)
        left_metadata = self._build_eye_metadata(output_pair.left)
        right_metadata = self._build_eye_metadata(output_pair.right)
        if self.shared_memory_writer is not None and self.shared_memory_config is not None:
            shared_memory_write_started_at_ns = time.monotonic_ns()
            shared_memory_metadata = self.shared_memory_writer.write_paired_frame(
                frame_id=output_pair.frame_id,
                timestamp_ms=output_pair.timestamp_ms,
                left_jpeg_bytes=output_pair.left.jpeg_bytes,
                right_jpeg_bytes=output_pair.right.jpeg_bytes,
            )
            shared_memory_write_completed_at_ns = time.monotonic_ns()
            published_at_ms = int(time.time() * 1000)
            header = PreviewPublisherFrameHeader(
                event_type=PREVIEW_FRAME_EVENT_TYPE,
                mode=PREVIEW_PUBLISHER_MODE,
                transport_mode="shared_memory",
                frame_id=output_pair.frame_id,
                timestamp_ms=output_pair.timestamp_ms,
                published_at_ms=published_at_ms,
                profile_name=self.config.active_profile.name,
                publish_fps=self.publish_fps,
                left=left_metadata,
                right=right_metadata,
                shared_memory=shared_memory_metadata,
            )
            frame_transport_write_started_at_ns = time.monotonic_ns()
            self._write_message(
                encode_shared_memory_frame_message(
                    self._build_frame_header_payload(header, output_pair)
                )
            )
            frame_emit_completed_at_ns = time.monotonic_ns()
            return _PreviewFrameEmitTiming(
                emit_started_at_ns=emit_started_at_ns,
                shared_memory_write_duration_ns=(
                    shared_memory_write_completed_at_ns
                    - shared_memory_write_started_at_ns
                ),
                frame_transport_write_duration_ns=(
                    frame_emit_completed_at_ns - frame_transport_write_started_at_ns
                ),
                frame_emit_completed_at_ns=frame_emit_completed_at_ns,
            )

        published_at_ms = int(time.time() * 1000)
        header = PreviewPublisherFrameHeader(
            event_type=PREVIEW_FRAME_EVENT_TYPE,
            mode=PREVIEW_PUBLISHER_MODE,
            transport_mode="inline_bytes",
            frame_id=output_pair.frame_id,
            timestamp_ms=output_pair.timestamp_ms,
            published_at_ms=published_at_ms,
            profile_name=self.config.active_profile.name,
            publish_fps=self.publish_fps,
            left=left_metadata,
            right=right_metadata,
        )
        frame_transport_write_started_at_ns = time.monotonic_ns()
        self._write_message(
            encode_frame_message(
                header_payload=self._build_frame_header_payload(header, output_pair),
                left_jpeg_bytes=output_pair.left.jpeg_bytes,
                right_jpeg_bytes=output_pair.right.jpeg_bytes,
            ),
        )
        frame_emit_completed_at_ns = time.monotonic_ns()
        return _PreviewFrameEmitTiming(
            emit_started_at_ns=emit_started_at_ns,
            shared_memory_write_duration_ns=None,
            frame_transport_write_duration_ns=(
                frame_emit_completed_at_ns - frame_transport_write_started_at_ns
            ),
            frame_emit_completed_at_ns=frame_emit_completed_at_ns,
        )

    def _build_eye_metadata(self, eye_frame: _EyeFrame) -> PreviewPublisherEyeMetadata:
        return PreviewPublisherEyeMetadata(
            eye=eye_frame.eye,
            sequence_id=eye_frame.sequence_id,
            received_at_ms=eye_frame.received_at_ms,
            mime_type=PREVIEW_IMAGE_MIME_TYPE,
            image_width=eye_frame.image_width,
            image_height=eye_frame.image_height,
            byte_size=len(eye_frame.jpeg_bytes),
        )

    def _build_frame_header_payload(
        self,
        header: PreviewPublisherFrameHeader,
        pair: _PairedPreviewFrame,
    ) -> dict[str, Any]:
        payload = header.to_dict()
        payload["capture_transport"] = self.capture_transport_mode
        payload["fallback_active"] = self.capture_transport_fallback_active
        payload["live_source_kind"] = self.live_source_kind
        payload["preview_output_width"] = self.preview_output_width
        payload["preview_output_height"] = self.preview_output_height
        payload["preview_jpeg_quality"] = self.preview_jpeg_quality
        payload["low_latency_mode"] = self.low_latency_mode_enabled
        payload["single_eye_mode"] = self.single_eye_measurement_eye
        if not self.timing_debug_enabled:
            return payload

        pair_capture_pts_ms = self._resolve_pair_capture_pts_ms(pair)
        pair_capture_pts_source = self._resolve_pair_capture_pts_source(pair)
        payload["timing_debug_enabled"] = True
        payload["preview_received_ms"] = pair.timestamp_ms
        payload["capture_pts_available"] = pair_capture_pts_ms is not None
        payload["capture_pts_source"] = (
            pair_capture_pts_source
            if pair_capture_pts_ms is not None and pair_capture_pts_source is not None
            else PREVIEW_CAPTURE_PTS_SOURCE_UNAVAILABLE
        )
        if pair_capture_pts_ms is not None:
            payload["capture_pts_ms"] = pair_capture_pts_ms
        if pair.left.capture_pts_ms is not None:
            payload["left"]["captured_at"] = pair.left.capture_pts_ms
        if pair.right.capture_pts_ms is not None:
            payload["right"]["captured_at"] = pair.right.capture_pts_ms
        return payload

    def _resolve_pair_capture_pts_ms(self, pair: _PairedPreviewFrame) -> int | None:
        capture_pts_values = [
            eye_capture_pts_ms
            for eye_capture_pts_ms in (
                pair.left.capture_pts_ms,
                pair.right.capture_pts_ms,
            )
            if eye_capture_pts_ms is not None
        ]
        if not capture_pts_values:
            return None
        return max(capture_pts_values)

    def _resolve_pair_capture_pts_source(self, pair: _PairedPreviewFrame) -> str | None:
        for eye_capture_pts_source in (
            pair.left.capture_pts_source,
            pair.right.capture_pts_source,
        ):
            if isinstance(eye_capture_pts_source, str) and eye_capture_pts_source != "":
                return eye_capture_pts_source
        return None

    def _resolve_buffer_capture_pts_debug_metadata(
        self, buffer: Any
    ) -> tuple[int | None, str | None]:
        if not self.capture_pts_debug_enabled:
            return (None, None)
        if self.gst is None or self.gst_pipeline is None:
            return (None, None)

        for timestamp_value, timestamp_source in (
            (int(buffer.pts), PREVIEW_CAPTURE_PTS_SOURCE_GSTREAMER_PTS),
            (int(buffer.dts), PREVIEW_CAPTURE_PTS_SOURCE_GSTREAMER_DTS),
        ):
            if timestamp_value == self.gst.CLOCK_TIME_NONE or timestamp_value < 0:
                continue
            capture_pts_ms = self._map_gst_running_time_to_epoch_ms(timestamp_value)
            if capture_pts_ms is not None:
                return (capture_pts_ms, timestamp_source)
        return (None, None)

    def _map_gst_running_time_to_epoch_ms(self, running_time_ns: int) -> int | None:
        if self.gst is None or self.gst_pipeline is None:
            return None
        gst_clock = self.gst_pipeline.get_clock()
        if gst_clock is None:
            return None
        base_time_ns = int(self.gst_pipeline.get_base_time())
        if base_time_ns == self.gst.CLOCK_TIME_NONE or base_time_ns <= 0:
            return None
        clock_time_ns = int(gst_clock.get_time())
        wall_clock_now_ns = time.time_ns()
        absolute_capture_clock_time_ns = base_time_ns + running_time_ns
        clock_to_epoch_offset_ns = wall_clock_now_ns - clock_time_ns
        return int((absolute_capture_clock_time_ns + clock_to_epoch_offset_ns) / 1_000_000)

    def _describe_gst_value(self, value: Any) -> str:
        for attribute_name in ("value_nick", "value_name"):
            attribute_value = getattr(value, attribute_name, None)
            if isinstance(attribute_value, str) and attribute_value != "":
                return attribute_value
        try:
            return str(int(value))
        except Exception:
            return str(value)

    def _log_appsink_state_snapshot(self, *, stage: str) -> None:
        if self.gst_pipeline is None or self.gst is None:
            return
        try:
            state_result, current_state, pending_state = self.gst_pipeline.get_state(0)
        except Exception as error:
            self.logger.warning(
                "JETSON APPSINK STATE snapshot stage=%s unavailable error=%s",
                stage,
                error,
            )
            return
        self.logger.info(
            "JETSON APPSINK STATE snapshot stage=%s result=%s current=%s pending=%s",
            stage,
            self._describe_gst_value(state_result),
            self._describe_gst_value(current_state),
            self._describe_gst_value(pending_state),
        )

    def _require_gst_element(self, element_name: str, *, description: str) -> Any:
        if self.gst_pipeline is None:
            raise RuntimeError("Jetson appsink pipeline is unavailable during element lookup.")
        element = self.gst_pipeline.get_by_name(element_name)
        if element is None:
            raise RuntimeError(
                f"Jetson preview appsink pipeline is missing {description} ({element_name})."
            )
        self.logger.info(
            "JETSON APPSINK ELEMENT lookup ok name=%s description=%s",
            element_name,
            description,
        )
        return element

    def _capture_startup_appsink_sample(self, *, eye: str, appsink: Any) -> bool:
        if self.gst is None:
            raise RuntimeError("Jetson appsink bindings are unavailable during startup sample read.")
        sample = appsink.emit("try-pull-sample", 0)
        if sample is None:
            return False
        buffer = sample.get_buffer()
        if buffer is None:
            raise RuntimeError(f"Jetson appsink startup sample for {eye} is missing its buffer.")
        mapped_successfully, map_info = buffer.map(self.gst.MapFlags.READ)
        if not mapped_successfully:
            raise RuntimeError(
                f"Jetson appsink startup sample for {eye} could not map its buffer for reading."
            )
        try:
            jpeg_bytes = bytes(map_info.data)
        finally:
            buffer.unmap(map_info)
        read_completed_at_ns = time.monotonic_ns()
        capture_pts_ms, capture_pts_source = self._resolve_buffer_capture_pts_debug_metadata(
            buffer
        )
        self._record_captured_camera_frame(
            eye,
            jpeg_bytes,
            image_width=self.preview_output_width,
            image_height=self.preview_output_height,
            read_completed_at_ns=read_completed_at_ns,
            parsed_at_ns=time.monotonic_ns(),
            capture_pts_ms=capture_pts_ms,
            capture_pts_source=capture_pts_source,
        )
        self.logger.info(
            "JETSON APPSINK FIRST FRAME received eye=%s bytes=%s capture_pts_ms=%s capture_pts_source=%s",
            eye,
            len(jpeg_bytes),
            capture_pts_ms if capture_pts_ms is not None else "-",
            capture_pts_source if capture_pts_source is not None else "-",
        )
        return True

    def _wait_for_startup_appsink_frames(self, *, timeout_seconds: float) -> None:
        pending_appsinks: dict[str, Any] = {}
        if self.left_appsink is not None:
            pending_appsinks["left"] = self.left_appsink
        if self.right_appsink is not None:
            pending_appsinks["right"] = self.right_appsink
        if not pending_appsinks:
            raise RuntimeError("Jetson appsink startup wait has no bound appsink elements.")

        self.logger.info(
            "JETSON APPSINK FIRST FRAME wait timeout_ms=%s eyes=%s",
            int(timeout_seconds * 1000),
            ",".join(sorted(pending_appsinks.keys())),
        )
        deadline = time.monotonic() + timeout_seconds
        while pending_appsinks and not self.stop_event.is_set():
            remaining_seconds = deadline - time.monotonic()
            if remaining_seconds <= 0:
                break
            self._poll_appsink_pipeline_bus(
                timeout_seconds=min(
                    PREVIEW_APPSINK_STARTUP_SAMPLE_POLL_SECONDS, max(0.0, remaining_seconds)
                )
            )
            if self.fatal_error_message is not None:
                raise RuntimeError(self.fatal_error_message)
            for eye, appsink in list(pending_appsinks.items()):
                if self._capture_startup_appsink_sample(eye=eye, appsink=appsink):
                    pending_appsinks.pop(eye, None)

        if pending_appsinks:
            pending_eyes = ",".join(sorted(pending_appsinks.keys()))
            raise RuntimeError(
                f"Jetson appsink startup timed out waiting for first frame(s): {pending_eyes}."
            )

    def _start_appsink_pipeline(self) -> None:
        appsink_stage = "load_bindings"
        try:
            self.logger.info(
                "JETSON APPSINK START begin profile=%s resolution=%sx%s fps=%s variant=%s",
                self.config.active_profile.name,
                self.preview_output_width,
                self.preview_output_height,
                self.config.camera.fps,
                self.preview_pipeline_variant.description,
            )
            self.gst = _load_preview_gst_bindings()
            self.logger.info("JETSON APPSINK GST bindings loaded")

            appsink_stage = "build_pipeline_description"
            pipeline_description = self._build_appsink_pipeline_description()
            self.logger.info(
                "JETSON APPSINK PIPELINE build ok variant=%s",
                self.preview_pipeline_variant.description,
            )
            self.logger.info(
                "Jetson preview appsink debug pipeline: %s",
                pipeline_description,
            )

            appsink_stage = "parse_launch"
            self.logger.info("JETSON APPSINK PIPELINE create begin")
            self.gst_pipeline = self.gst.parse_launch(pipeline_description)
            self.logger.info("JETSON APPSINK PIPELINE created")

            appsink_stage = "get_bus"
            self.gst_bus = self.gst_pipeline.get_bus()
            if self.gst_bus is None:
                raise RuntimeError("Jetson appsink pipeline did not provide a GStreamer bus.")
            self.logger.info("JETSON APPSINK BUS attached")

            appsink_stage = "lookup_primary_elements"
            self.left_appsink = self._require_gst_element(
                PREVIEW_LEFT_APPSINK_NAME,
                description="left eye appsink",
            )
            self.right_appsink = self._require_gst_element(
                PREVIEW_RIGHT_APPSINK_NAME,
                description="right eye appsink",
            )
            if self.single_eye_measurement_eye is not None:
                single_eye_source = self._require_gst_element(
                    PREVIEW_SINGLE_EYE_SOURCE_NAME,
                    description="single-eye camera source",
                )
                self.left_camera_source = single_eye_source
                self.right_camera_source = single_eye_source
                single_eye_balance = self._require_gst_element(
                    PREVIEW_SINGLE_EYE_POSTPROCESS_BALANCE_NAME,
                    description="single-eye videobalance",
                )
                self.left_postprocess_balance = single_eye_balance
                self.right_postprocess_balance = single_eye_balance
                self.single_edge_input_appsink = None
                self.single_edge_input_valve = None
                self.left_edge_input_appsink = None
                self.right_edge_input_appsink = None
                self.left_edge_input_valve = None
                self.right_edge_input_valve = None
            else:
                self.left_camera_source = self._require_gst_element(
                    PREVIEW_LEFT_SOURCE_NAME,
                    description="left camera source",
                )
                self.right_camera_source = self._require_gst_element(
                    PREVIEW_RIGHT_SOURCE_NAME,
                    description="right camera source",
                )
                self.left_postprocess_balance = self._require_gst_element(
                    PREVIEW_LEFT_POSTPROCESS_BALANCE_NAME,
                    description="left postprocess balance",
                )
                self.right_postprocess_balance = self._require_gst_element(
                    PREVIEW_RIGHT_POSTPROCESS_BALANCE_NAME,
                    description="right postprocess balance",
                )
                self.left_edge_input_appsink = None
                self.right_edge_input_appsink = None
                self.single_edge_input_appsink = None
                self.left_edge_input_valve = None
                self.right_edge_input_valve = None
                self.single_edge_input_valve = None

            appsink_stage = "configure_appsinks"
            for appsink_name, appsink in (
                (PREVIEW_LEFT_APPSINK_NAME, self.left_appsink),
                (PREVIEW_RIGHT_APPSINK_NAME, self.right_appsink),
            ):
                if appsink is None:
                    continue
                appsink.set_property("emit-signals", False)
                appsink.set_property("sync", False)
                appsink.set_property("max-buffers", 1)
                appsink.set_property("drop", True)
                if appsink.find_property("wait-on-eos") is not None:
                    appsink.set_property("wait-on-eos", False)
                if appsink.find_property("enable-last-sample") is not None:
                    appsink.set_property("enable-last-sample", False)
                self.logger.info(
                    "JETSON APPSINK ELEMENT bind ok name=%s emit_signals=false sync=false max_buffers=1 drop=true",
                    appsink_name,
                )

            appsink_stage = "set_state_playing"
            self.logger.info("JETSON APPSINK STATE set PLAYING requested")
            state_change = self.gst_pipeline.set_state(self.gst.State.PLAYING)
            self.logger.info(
                "JETSON APPSINK STATE set PLAYING result=%s",
                self._describe_gst_value(state_change),
            )
            self._log_appsink_state_snapshot(stage="post_set_playing")
            if state_change == self.gst.StateChangeReturn.FAILURE:
                raise RuntimeError("Jetson preview appsink pipeline failed to enter PLAYING state.")

            appsink_stage = "wait_first_frames"
            self._wait_for_startup_appsink_frames(
                timeout_seconds=PREVIEW_PIPELINE_STARTUP_PROBE_SECONDS
            )
            self._log_appsink_state_snapshot(stage="post_first_frames")

            appsink_stage = "apply_operator_state"
            self._apply_operator_state_to_runtime(self.operator_state_store.snapshot())
            self.logger.info("JETSON APPSINK START success")
        except Exception as error:
            self.logger.error(
                "JETSON APPSINK FAILURE stage=%s error=%s",
                appsink_stage,
                error,
            )
            self.logger.exception(
                "JETSON APPSINK FAILURE TRACE stage=%s",
                appsink_stage,
            )
            raise

    def _build_appsink_pipeline_description(self) -> str:
        caps = (
            "video/x-raw(memory:NVMM),"
            f"width={self.preview_output_width},"
            f"height={self.preview_output_height},"
            f"framerate={self.config.camera.framerate_fraction}"
        )
        if self.single_eye_measurement_eye is not None:
            self.logger.info(
                "Jetson preview appsink single-eye measurement mode: eye=%s sensor_id=%s env=%s mirrored_to_stereo_outputs=true",
                self.single_eye_measurement_eye,
                self._resolve_single_eye_measurement_sensor_id(),
                PREVIEW_SINGLE_EYE_ENV_VAR,
            )
            tokens = self._build_single_eye_mirrored_appsink_pipeline_tokens(caps=caps)
        else:
            tokens = self._build_dual_eye_appsink_pipeline_tokens(caps=caps)
        return " ".join(tokens)

    def _build_dual_eye_appsink_pipeline_tokens(self, *, caps: str) -> list[str]:
        return [
            "nvarguscamerasrc",
            f"name={PREVIEW_LEFT_SOURCE_NAME}",
            f"sensor-id={self.config.camera.left_sensor_id}",
            "!",
            caps,
            "!",
            *self._build_preview_encoder_prefix(),
            "!",
            *self._build_preview_jpeg_output_branch_tokens(
                balance_name=PREVIEW_LEFT_POSTPROCESS_BALANCE_NAME,
                appsink_name=PREVIEW_LEFT_APPSINK_NAME,
            ),
            "nvarguscamerasrc",
            f"name={PREVIEW_RIGHT_SOURCE_NAME}",
            f"sensor-id={self.config.camera.right_sensor_id}",
            "!",
            caps,
            "!",
            *self._build_preview_encoder_prefix(),
            "!",
            *self._build_preview_jpeg_output_branch_tokens(
                balance_name=PREVIEW_RIGHT_POSTPROCESS_BALANCE_NAME,
                appsink_name=PREVIEW_RIGHT_APPSINK_NAME,
            ),
        ]

    def _build_single_eye_mirrored_appsink_pipeline_tokens(self, *, caps: str) -> list[str]:
        sensor_id = self._resolve_single_eye_measurement_sensor_id()
        return [
            "nvarguscamerasrc",
            f"name={PREVIEW_SINGLE_EYE_SOURCE_NAME}",
            f"sensor-id={sensor_id}",
            "!",
            caps,
            "!",
            *self._build_preview_encoder_prefix(),
            "!",
            *self._build_single_eye_jpeg_output_branch_tokens(
                balance_name=PREVIEW_SINGLE_EYE_POSTPROCESS_BALANCE_NAME,
            ),
        ]

    def _build_preview_jpeg_output_branch_tokens(
        self,
        *,
        balance_name: str,
        appsink_name: str,
    ) -> list[str]:
        return [
            *self._build_preview_postprocess_tokens(balance_name=balance_name),
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            self.preview_pipeline_variant.encoder_name,
            f"quality={self.preview_jpeg_quality}",
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            "appsink",
            f"name={appsink_name}",
            "emit-signals=false",
            "sync=false",
            "max-buffers=1",
            "drop=true",
            "wait-on-eos=false",
        ]

    def _build_single_eye_jpeg_output_branch_tokens(
        self,
        *,
        balance_name: str,
    ) -> list[str]:
        return [
            *self._build_preview_postprocess_tokens(balance_name=balance_name),
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            self.preview_pipeline_variant.encoder_name,
            f"quality={self.preview_jpeg_quality}",
            "!",
            "tee",
            f"name={PREVIEW_SINGLE_EYE_TEE_NAME}",
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            "appsink",
            f"name={PREVIEW_LEFT_APPSINK_NAME}",
            "emit-signals=false",
            "sync=false",
            "max-buffers=1",
            "drop=true",
            "wait-on-eos=false",
            f"{PREVIEW_SINGLE_EYE_TEE_NAME}.",
            "!",
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            "appsink",
            f"name={PREVIEW_RIGHT_APPSINK_NAME}",
            "emit-signals=false",
            "sync=false",
            "max-buffers=1",
            "drop=true",
            "wait-on-eos=false",
        ]

    def _build_preview_postprocess_tokens(self, *, balance_name: str) -> list[str]:
        if self.preview_pipeline_variant.encoder_name == PREVIEW_HARDWARE_JPEG_ENCODER:
            return [
                "queue",
                "max-size-buffers=1",
                "leaky=downstream",
                "!",
                "nvvidconv",
                "!",
                "capsfilter",
                "caps=video/x-raw,format=NV12",
                "!",
                "videobalance",
                f"name={balance_name}",
                "brightness=0.0",
                "contrast=1.0",
                "saturation=1.0",
                "!",
                "nvvidconv",
                "!",
                "capsfilter",
                f"caps={PREVIEW_HARDWARE_JPEG_CAPS}",
            ]

        return [
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            "videobalance",
            f"name={balance_name}",
            "brightness=0.0",
            "contrast=1.0",
            "saturation=1.0",
            "!",
            "capsfilter",
            f"caps={PREVIEW_SOFTWARE_JPEG_CAPS}",
        ]

    def _build_preview_edge_input_tokens(
        self,
        *,
        valve_name: str,
        appsink_name: str,
    ) -> list[str]:
        return [
            "queue",
            "max-size-buffers=1",
            "leaky=downstream",
            "!",
            "valve",
            f"name={valve_name}",
            "drop=true",
            "drop-mode=forward-sticky-events",
            "!",
            "nvvidconv",
            "output-buffers=1",
            "interpolation-method=1",
            "!",
            "capsfilter",
            f"caps={PREVIEW_EDGE_WORKER_INPUT_CAPS}",
            "!",
            "appsink",
            f"name={appsink_name}",
            "emit-signals=false",
            "sync=false",
            "max-buffers=1",
            "drop=true",
            "wait-on-eos=false",
        ]

    def _poll_appsink_pipeline_bus(self, *, timeout_seconds: float) -> None:
        if self.gst is None or self.gst_bus is None:
            time.sleep(timeout_seconds)
            return
        timeout_ns = int(max(0.0, timeout_seconds) * 1_000_000_000)
        message_types = (
            self.gst.MessageType.ERROR
            | self.gst.MessageType.EOS
            | self.gst.MessageType.WARNING
        )
        message = self.gst_bus.timed_pop_filtered(timeout_ns, message_types)
        while message is not None:
            if message.type == self.gst.MessageType.ERROR:
                error, debug_text = message.parse_error()
                details = f" {debug_text}" if debug_text else ""
                self._set_fatal_error(
                    f"Preview appsink pipeline error: {error.message}.{details}".strip()
                )
                return
            if message.type == self.gst.MessageType.EOS:
                self._set_fatal_error("Preview appsink pipeline reached EOS unexpectedly.")
                return
            if message.type == self.gst.MessageType.WARNING:
                warning, debug_text = message.parse_warning()
                if debug_text:
                    self.logger.warning(
                        "[preview-gst] %s (%s)", warning.message, debug_text
                    )
                else:
                    self.logger.warning("[preview-gst] %s", warning.message)
            message = self.gst_bus.timed_pop_filtered(0, message_types)

    def _stream_pipeline_stderr(self) -> None:
        if self.pipeline_process is None or self.pipeline_process.stderr is None:
            return

        try:
            while not self.stop_event.is_set():
                line = self.pipeline_process.stderr.readline()
                if not line:
                    return
                message = line.decode("utf-8", errors="replace").strip()
                if message:
                    self.logger.info("[preview-gst] %s", message)
        except Exception as error:
            if not self.stop_event.is_set():
                self._set_fatal_error(f"Preview pipeline stderr reader failed: {error}")

    def _emit_status(self, preview_state: str, status_text: str) -> None:
        with self.state_lock:
            if (
                preview_state == self.current_state
                and status_text == self.current_status_text
            ):
                return
            self.current_state = preview_state
            self.current_status_text = status_text

        event = PreviewPublisherStatusEvent(
            event_type=PREVIEW_STATUS_EVENT_TYPE,
            preview_state=preview_state,
            status_text=status_text,
            timestamp_ms=int(time.time() * 1000),
            profile_name=self.config.active_profile.name,
            publish_fps=self.publish_fps,
            frames_emitted=self.frames_emitted,
            last_frame_id=self.last_emitted_frame_id,
        )
        payload = event.to_dict()
        payload["capture_transport"] = self.capture_transport_mode
        payload["fallback_active"] = self.capture_transport_fallback_active
        payload["live_source_kind"] = self.live_source_kind
        payload["preview_output_width"] = self.preview_output_width
        payload["preview_output_height"] = self.preview_output_height
        payload["preview_jpeg_quality"] = self.preview_jpeg_quality
        payload["low_latency_mode"] = self.low_latency_mode_enabled
        payload["single_eye_mode"] = self.single_eye_measurement_eye
        self._write_message(encode_status_message(payload))

    def _try_emit_status(self, preview_state: str, status_text: str) -> None:
        try:
            self._emit_status(preview_state, status_text)
        except RuntimeError:
            pass

    def _write_message(self, payload_bytes: bytes) -> None:
        try:
            with self.stdout_lock:
                sys.stdout.buffer.write(payload_bytes)
                sys.stdout.buffer.flush()
        except OSError as error:
            self._set_fatal_error(
                f"Preview publisher transport write failed: {error}",
            )
            raise RuntimeError(
                f"Preview publisher transport write failed: {error}",
            ) from error

    def _set_fatal_error(self, message: str) -> None:
        with self.state_lock:
            if self.fatal_error_message is not None:
                return
            self.fatal_error_message = message
        self._log_camera_stream_stop(f"fatal_error:{message}")
        self.stop_event.set()
        with self.eye_condition:
            self.eye_condition.notify_all()
        with self.pair_condition:
            self.pair_condition.notify_all()
        with self.edge_input_condition:
            self.edge_input_condition.notify_all()


class _JpegStreamParser:
    def __init__(self) -> None:
        self.buffer = bytearray()

    def feed(self, chunk: bytes) -> list[bytes]:
        self.buffer.extend(chunk)
        frames: list[bytes] = []
        while True:
            start_index = self.buffer.find(JPEG_START_MARKER)
            if start_index < 0:
                if len(self.buffer) > 2:
                    self.buffer = self.buffer[-2:]
                return frames

            if start_index > 0:
                del self.buffer[:start_index]

            end_index = self.buffer.find(JPEG_END_MARKER, 2)
            if end_index < 0:
                if len(self.buffer) > JPEG_STREAM_BUFFER_LIMIT_BYTES:
                    raise RuntimeError(
                        "Preview JPEG stream buffer exceeded the safety limit while waiting for EOI.",
                    )
                return frames

            frame_bytes = bytes(self.buffer[: end_index + 2])
            del self.buffer[: end_index + 2]
            frames.append(frame_bytes)


class _PreviewStageProbe:
    def __init__(self, *, logger: Any, config: _PreviewStageProbeConfig) -> None:
        self.logger = logger
        self.config = config
        self.lock = threading.Lock()
        self.summary_written = False
        self.left_read_completed_ns: list[int] = []
        self.right_read_completed_ns: list[int] = []
        self.left_parsed_ns: list[int] = []
        self.right_parsed_ns: list[int] = []
        self.left_recorded_ns: list[int] = []
        self.right_recorded_ns: list[int] = []
        self.pair_formed_ns: list[int] = []
        self.frame_emit_completed_ns: list[int] = []
        self.loop_completed_ns: list[int] = []
        self.left_read_to_parse_ns: list[int] = []
        self.right_read_to_parse_ns: list[int] = []
        self.left_parse_to_record_ns: list[int] = []
        self.right_parse_to_record_ns: list[int] = []
        self.record_to_pair_latest_eye_ns: list[int] = []
        self.pair_input_record_skew_ns: list[int] = []
        self.assigned_frame_ids: list[int] = []
        self.emitted_frame_ids: list[int] = []
        self.skipped_pair_versions_before_emit = 0
        self.skipped_pair_version_gap_events = 0
        self.skipped_assigned_frame_ids_before_emit = 0
        self.skipped_assigned_frame_id_gap_events = 0
        self.emit_started_after_deadline_ns: list[int] = []
        self.pair_to_emit_start_ns: list[int] = []
        self.frame_emit_total_ns: list[int] = []
        self.shared_memory_write_ns: list[int] = []
        self.frame_transport_write_ns: list[int] = []
        self.frame_emit_to_loop_complete_ns: list[int] = []
        self.status_transport_write_ns: list[int] = []

    def record_eye_frame(self, eye_frame: _EyeFrame) -> None:
        with self.lock:
            if eye_frame.eye == "left":
                self._record_eye_stage(
                    read_completed_ns=self.left_read_completed_ns,
                    parsed_ns=self.left_parsed_ns,
                    recorded_ns=self.left_recorded_ns,
                    read_to_parse_ns=self.left_read_to_parse_ns,
                    parse_to_record_ns=self.left_parse_to_record_ns,
                    eye_frame=eye_frame,
                )
            else:
                self._record_eye_stage(
                    read_completed_ns=self.right_read_completed_ns,
                    parsed_ns=self.right_parsed_ns,
                    recorded_ns=self.right_recorded_ns,
                    read_to_parse_ns=self.right_read_to_parse_ns,
                    parse_to_record_ns=self.right_parse_to_record_ns,
                    eye_frame=eye_frame,
                )

    def _record_eye_stage(
        self,
        *,
        read_completed_ns: list[int],
        parsed_ns: list[int],
        recorded_ns: list[int],
        read_to_parse_ns: list[int],
        parse_to_record_ns: list[int],
        eye_frame: _EyeFrame,
    ) -> None:
        if eye_frame.read_completed_at_ns is not None:
            read_completed_ns.append(eye_frame.read_completed_at_ns)
        if eye_frame.parsed_at_ns is not None:
            parsed_ns.append(eye_frame.parsed_at_ns)
        if eye_frame.recorded_at_ns is not None:
            recorded_ns.append(eye_frame.recorded_at_ns)
        if (
            eye_frame.read_completed_at_ns is not None
            and eye_frame.parsed_at_ns is not None
        ):
            read_to_parse_ns.append(
                eye_frame.parsed_at_ns - eye_frame.read_completed_at_ns
            )
        if eye_frame.parsed_at_ns is not None and eye_frame.recorded_at_ns is not None:
            parse_to_record_ns.append(
                eye_frame.recorded_at_ns - eye_frame.parsed_at_ns
            )

    def record_pair(self, pair: _PairedPreviewFrame) -> None:
        with self.lock:
            self.assigned_frame_ids.append(pair.frame_id)
            if pair.formed_at_ns is not None:
                self.pair_formed_ns.append(pair.formed_at_ns)
                if (
                    pair.left.recorded_at_ns is not None
                    and pair.right.recorded_at_ns is not None
                ):
                    self.record_to_pair_latest_eye_ns.append(
                        pair.formed_at_ns
                        - max(pair.left.recorded_at_ns, pair.right.recorded_at_ns)
                    )
                    self.pair_input_record_skew_ns.append(
                        abs(pair.left.recorded_at_ns - pair.right.recorded_at_ns)
                    )

    def record_emit(
        self,
        *,
        pair: _PairedPreviewFrame,
        emit_timing: _PreviewFrameEmitTiming,
        selected_pair_version: int,
        previous_emitted_pair_version: int,
        previous_emitted_frame_id: int | None,
        emit_started_after_deadline_ns: int | None,
        status_transport_write_duration_ns: int,
        loop_completed_at_ns: int,
    ) -> None:
        summary_payload: dict[str, Any] | None = None
        with self.lock:
            self.emitted_frame_ids.append(pair.frame_id)
            self.frame_emit_completed_ns.append(emit_timing.frame_emit_completed_at_ns)
            self.loop_completed_ns.append(loop_completed_at_ns)
            self.frame_emit_total_ns.append(
                emit_timing.frame_emit_completed_at_ns - emit_timing.emit_started_at_ns
            )
            self.frame_transport_write_ns.append(
                emit_timing.frame_transport_write_duration_ns
            )
            self.status_transport_write_ns.append(status_transport_write_duration_ns)
            self.frame_emit_to_loop_complete_ns.append(
                loop_completed_at_ns - emit_timing.frame_emit_completed_at_ns
            )
            if emit_timing.shared_memory_write_duration_ns is not None:
                self.shared_memory_write_ns.append(
                    emit_timing.shared_memory_write_duration_ns
                )
            skipped_pair_versions = max(
                0,
                selected_pair_version - previous_emitted_pair_version - 1,
            )
            if skipped_pair_versions > 0:
                self.skipped_pair_versions_before_emit += skipped_pair_versions
                self.skipped_pair_version_gap_events += 1
            if previous_emitted_frame_id is not None:
                skipped_assigned_frame_ids = max(
                    0,
                    pair.frame_id - previous_emitted_frame_id - 1,
                )
                if skipped_assigned_frame_ids > 0:
                    self.skipped_assigned_frame_ids_before_emit += (
                        skipped_assigned_frame_ids
                    )
                    self.skipped_assigned_frame_id_gap_events += 1
            if (
                emit_started_after_deadline_ns is not None
                and emit_started_after_deadline_ns >= 0
            ):
                self.emit_started_after_deadline_ns.append(
                    emit_started_after_deadline_ns
                )
            if pair.formed_at_ns is not None:
                self.pair_to_emit_start_ns.append(
                    emit_timing.emit_started_at_ns - pair.formed_at_ns
                )
            if (
                not self.summary_written
                and len(self.loop_completed_ns) >= self.config.target_frames
            ):
                self.summary_written = True
                summary_payload = self._build_summary_unlocked()
        if summary_payload is not None:
            self._write_summary(summary_payload)

    def flush_summary(self) -> None:
        summary_payload: dict[str, Any] | None = None
        with self.lock:
            if self.summary_written:
                return
            self.summary_written = True
            summary_payload = self._build_summary_unlocked()
        self._write_summary(summary_payload)

    def _build_summary_unlocked(self) -> dict[str, Any]:
        return {
            "targetFrames": self.config.target_frames,
            "leftEye": {
                "readComplete": _summarize_event_cadence(self.left_read_completed_ns),
                "jpegParseComplete": _summarize_event_cadence(self.left_parsed_ns),
                "recordEyeFrame": _summarize_event_cadence(self.left_recorded_ns),
                "readCompleteToParseCompleteMs": _summarize_ns_durations(
                    self.left_read_to_parse_ns
                ),
                "parseCompleteToRecordEyeFrameMs": _summarize_ns_durations(
                    self.left_parse_to_record_ns
                ),
            },
            "rightEye": {
                "readComplete": _summarize_event_cadence(self.right_read_completed_ns),
                "jpegParseComplete": _summarize_event_cadence(self.right_parsed_ns),
                "recordEyeFrame": _summarize_event_cadence(self.right_recorded_ns),
                "readCompleteToParseCompleteMs": _summarize_ns_durations(
                    self.right_read_to_parse_ns
                ),
                "parseCompleteToRecordEyeFrameMs": _summarize_ns_durations(
                    self.right_parse_to_record_ns
                ),
            },
            "pairFormation": _summarize_event_cadence(self.pair_formed_ns),
            "frameIdAssigned": _summarize_int_sequence(self.assigned_frame_ids),
            "frameIdEmitted": _summarize_int_sequence(self.emitted_frame_ids),
            "formedPairsNotEmittedBySummaryCount": max(
                0,
                len(self.assigned_frame_ids) - len(self.emitted_frame_ids),
            ),
            "skippedPairVersionsBeforeEmitCount": self.skipped_pair_versions_before_emit,
            "skippedPairVersionGapEvents": self.skipped_pair_version_gap_events,
            "skippedAssignedFrameIdsBeforeEmitCount": (
                self.skipped_assigned_frame_ids_before_emit
            ),
            "skippedAssignedFrameIdGapEvents": (
                self.skipped_assigned_frame_id_gap_events
            ),
            "frameEmitComplete": _summarize_event_cadence(self.frame_emit_completed_ns),
            "loopCompleteAfterStatus": _summarize_event_cadence(self.loop_completed_ns),
            "pairInputRecordSkewMs": _summarize_ns_durations(
                self.pair_input_record_skew_ns
            ),
            "recordToPairLatestEyeMs": _summarize_ns_durations(
                self.record_to_pair_latest_eye_ns
            ),
            "emitStartedAfterDeadlineMs": _summarize_ns_durations(
                self.emit_started_after_deadline_ns
            ),
            "pairToEmitStartMs": _summarize_ns_durations(self.pair_to_emit_start_ns),
            "frameEmitTotalMs": _summarize_ns_durations(self.frame_emit_total_ns),
            "sharedMemoryWriteMs": _summarize_ns_durations(self.shared_memory_write_ns),
            "frameTransportWriteMs": _summarize_ns_durations(
                self.frame_transport_write_ns
            ),
            "frameEmitCompleteToLoopCompleteMs": _summarize_ns_durations(
                self.frame_emit_to_loop_complete_ns
            ),
            "statusTransportWriteMs": _summarize_ns_durations(
                self.status_transport_write_ns
            ),
        }

    def _write_summary(self, payload: dict[str, Any]) -> None:
        self.config.summary_path.parent.mkdir(parents=True, exist_ok=True)
        with self.config.summary_path.open("w", encoding="utf-8") as summary_file:
            json.dump(payload, summary_file, indent=2)
            summary_file.write("\n")
        self.logger.info(
            "Jetson preview stage probe summary written: path=%s target_frames=%s",
            self.config.summary_path,
            self.config.target_frames,
        )


def run_preview_publisher(
    config: AppConfig,
    publish_fps: float | None,
    logger: Any,
    shared_memory_path: str | None = None,
    shared_memory_slot_count: int | None = None,
    shared_memory_slot_size_bytes: int | None = None,
) -> int:
    resolved_publish_fps = _resolve_publish_fps(config, publish_fps)
    shared_memory_config = _build_shared_memory_config(
        path_value=shared_memory_path,
        slot_count=shared_memory_slot_count,
        slot_size_bytes=shared_memory_slot_size_bytes,
    )
    publisher = PersistentStereoPreviewPublisher(
        config=config,
        publish_fps=resolved_publish_fps,
        logger=logger,
        shared_memory_config=shared_memory_config,
    )
    return publisher.run()


def _resolve_publish_fps(config: AppConfig, publish_fps: float | None) -> float:
    if publish_fps is None:
        return float(config.camera.fps)
    if publish_fps <= 0:
        raise ValueError("preview_publish_fps must be greater than zero.")
    return float(publish_fps)


def _resolve_preview_jpeg_pipeline_variants(
    *,
    gst_inspect_binary: str,
    flip_method: int,
) -> tuple[_PreviewJpegPipelineVariant, ...]:
    hardware_encoder_available = _gst_element_available(
        gst_inspect_binary=gst_inspect_binary,
        element_name=PREVIEW_HARDWARE_JPEG_ENCODER,
    )

    variants: list[_PreviewJpegPipelineVariant] = []
    if hardware_encoder_available and flip_method == 0:
        variants.append(
            _PreviewJpegPipelineVariant(
                encoder_name=PREVIEW_HARDWARE_JPEG_ENCODER,
                caps=PREVIEW_HARDWARE_JPEG_CAPS,
                bypass_nvvidconv=True,
                description="direct nvarguscamerasrc -> nvjpegenc NVMM/NV12 path",
            )
        )

    if hardware_encoder_available:
        variants.append(
            _PreviewJpegPipelineVariant(
                encoder_name=PREVIEW_HARDWARE_JPEG_ENCODER,
                caps=PREVIEW_HARDWARE_JPEG_CAPS,
                bypass_nvvidconv=False,
                description="nvvidconv -> nvjpegenc NVMM/NV12 path",
            )
        )
    else:
        variants.append(
            _PreviewJpegPipelineVariant(
                encoder_name=PREVIEW_SOFTWARE_JPEG_ENCODER,
                caps=PREVIEW_SOFTWARE_JPEG_CAPS,
                bypass_nvvidconv=False,
                description="nvvidconv -> jpegenc system-memory I420 path",
            )
        )

    return tuple(variants)


def _coerce_finite_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not (float("-inf") < parsed < float("inf")):
        return None
    return parsed


def _clamp_float(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def _map_brightness_to_exposure_compensation(brightness: float) -> float:
    clamped_brightness = _clamp_float(brightness, 0.5, 2.0)
    if clamped_brightness <= 1.0:
        return _lerp(-2.0, 0.0, (clamped_brightness - 0.5) / 0.5)
    return _lerp(0.0, 2.0, clamped_brightness - 1.0)


def _format_fixed_gain_range(gain: float) -> str:
    clamped_gain = _clamp_float(gain, 1.0, 8.0)
    return f"{clamped_gain:.3f} {clamped_gain:.3f}"


def _map_brightness_to_digital_gain_boost(brightness: float) -> float:
    clamped_brightness = _clamp_float(brightness, 0.5, 2.0)
    if clamped_brightness <= 1.0:
        return 1.0
    return _lerp(1.0, 2.0, clamped_brightness - 1.0)


def _map_gain_to_analog_gain(gain: float) -> float:
    clamped_gain = _clamp_float(gain, 0.5, 3.0)
    if clamped_gain <= 1.0:
        return 1.0
    return _lerp(1.0, 4.0, (clamped_gain - 1.0) / 2.0)


def _map_gain_to_digital_gain(gain: float) -> float:
    clamped_gain = _clamp_float(gain, 0.5, 3.0)
    if clamped_gain <= 1.0:
        return 1.0
    return _lerp(1.0, 2.0, (clamped_gain - 1.0) / 2.0)


def _resolve_final_digital_gain(
    *,
    brightness_digital_boost: float,
    gain_digital_value: float,
) -> float:
    return _clamp_float(brightness_digital_boost * gain_digital_value, 1.0, 8.0)


def _resolve_postprocess_brightness_factor(
    *,
    brightness_requested: float,
    gain_requested: float,
) -> float:
    brightness_factor = _map_postprocess_control_to_factor(
        requested_value=brightness_requested,
        minimum_input=0.5,
        neutral_input=1.0,
        maximum_input=2.0,
        minimum_factor=0.35,
        maximum_factor=3.0,
    )
    gain_factor = _map_postprocess_control_to_factor(
        requested_value=gain_requested,
        minimum_input=0.5,
        neutral_input=1.0,
        maximum_input=3.0,
        minimum_factor=0.75,
        maximum_factor=2.0,
    )
    return _clamp_float(brightness_factor * gain_factor, 0.25, 3.0)


def _map_postprocess_control_to_factor(
    *,
    requested_value: float,
    minimum_input: float,
    neutral_input: float,
    maximum_input: float,
    minimum_factor: float,
    maximum_factor: float,
) -> float:
    clamped_value = _clamp_float(requested_value, minimum_input, maximum_input)
    if clamped_value <= neutral_input:
        return _lerp(
            minimum_factor,
            1.0,
            (clamped_value - minimum_input) / (neutral_input - minimum_input),
        )
    return _lerp(
        1.0,
        maximum_factor,
        (clamped_value - neutral_input) / (maximum_input - neutral_input),
    )


def _map_postprocess_factor_to_balance_brightness(postprocess_factor: float) -> float:
    if postprocess_factor >= 1.0:
        return _clamp_float((postprocess_factor - 1.0) * 0.5, 0.0, 1.0)
    return _clamp_float(-(1.0 - postprocess_factor) * 0.85, -1.0, 0.0)


def _map_postprocess_factor_to_balance_contrast(postprocess_factor: float) -> float:
    if postprocess_factor >= 1.0:
        return _clamp_float(1.0 + ((postprocess_factor - 1.0) * 0.75), 1.0, 2.0)
    return _clamp_float(postprocess_factor, 0.0, 1.0)


def _resolve_edge_threshold_settings(edge_threshold: float) -> _EdgeThresholdSettings:
    threshold = _clamp_float(edge_threshold, 0.0, 1.0)
    strong_threshold = _lerp(20.0, 140.0, threshold)
    weak_threshold = max(4.0, strong_threshold * 0.4)
    return _EdgeThresholdSettings(
        strong_threshold=strong_threshold,
        weak_threshold=weak_threshold,
    )


def _resolve_edge_overlay_color_bgr() -> tuple[int, int, int]:
    color = PREVIEW_EDGE_COMPOSITE_COLOR_PRESETS.get(
        PREVIEW_EDGE_COMPOSITE_COLOR_NAME
    )
    if color is not None:
        return color
    return PREVIEW_EDGE_COMPOSITE_COLOR_PRESETS["amber"]


def _merge_edge_hotpath_timings(
    left_timing: _EdgeHotpathTiming, right_timing: _EdgeHotpathTiming
) -> _EdgeHotpathTiming:
    return _EdgeHotpathTiming(
        decode_ms=left_timing.decode_ms + right_timing.decode_ms,
        canny_ms=left_timing.canny_ms + right_timing.canny_ms,
        composite_ms=left_timing.composite_ms + right_timing.composite_ms,
        encode_ms=left_timing.encode_ms + right_timing.encode_ms,
        total_ms=left_timing.total_ms + right_timing.total_ms,
    )


def _composite_edge_overlay(*, base_bgr: np.ndarray, edge_mask: np.ndarray) -> np.ndarray:
    # EDGE MODE: hybrid live-video overlay
    # preserve scene readability, do not black out base image
    composite_bgr = cv2.convertScaleAbs(
        base_bgr, alpha=PREVIEW_EDGE_COMPOSITE_BASE_DIM_FACTOR, beta=0
    )
    overlay_color_bgr = _resolve_edge_overlay_color_bgr()
    if (
        PREVIEW_EDGE_COMPOSITE_GLOW_ALPHA > 0.0
        and PREVIEW_EDGE_COMPOSITE_GLOW_KERNEL_SIZE > 1
    ):
        overlay_color_float = np.asarray(overlay_color_bgr, dtype=np.float32)
        glow_kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE,
            (
                PREVIEW_EDGE_COMPOSITE_GLOW_KERNEL_SIZE,
                PREVIEW_EDGE_COMPOSITE_GLOW_KERNEL_SIZE,
            ),
        )
        glow_mask = cv2.dilate(edge_mask, glow_kernel, iterations=1)
        glow_pixels = glow_mask != 0
        if np.any(glow_pixels):
            glow_base = composite_bgr[glow_pixels].astype(np.float32)
            composite_bgr[glow_pixels] = np.clip(
                (glow_base * (1.0 - PREVIEW_EDGE_COMPOSITE_GLOW_ALPHA))
                + (overlay_color_float * PREVIEW_EDGE_COMPOSITE_GLOW_ALPHA),
                0,
                255,
            ).astype(np.uint8)

    edge_pixels = edge_mask != 0
    if np.any(edge_pixels):
        if PREVIEW_EDGE_COMPOSITE_CONTOUR_ALPHA >= 0.999:
            composite_bgr[edge_pixels] = overlay_color_bgr
        else:
            overlay_color_float = np.asarray(overlay_color_bgr, dtype=np.float32)
            contour_base = composite_bgr[edge_pixels].astype(np.float32)
            composite_bgr[edge_pixels] = np.clip(
                (contour_base * (1.0 - PREVIEW_EDGE_COMPOSITE_CONTOUR_ALPHA))
                + (overlay_color_float * PREVIEW_EDGE_COMPOSITE_CONTOUR_ALPHA),
                0,
                255,
            ).astype(np.uint8)
    return composite_bgr


class _VpiCudaEdgeContourRenderer:
    backend_name = "vpi_cuda"

    def render_edges(
        self,
        gray_image: np.ndarray,
        *,
        threshold_settings: _EdgeThresholdSettings,
    ) -> np.ndarray:
        with vpi.Backend.CUDA:
            return vpi.asimage(gray_image).canny(
                thresh_strong=threshold_settings.strong_threshold,
                thresh_weak=threshold_settings.weak_threshold,
                edge_value=255,
                nonedge_value=0,
            ).cpu()


class _OpenCvEdgeContourRenderer:
    backend_name = "opencv_cpu"

    def render_edges(
        self,
        gray_image: np.ndarray,
        *,
        threshold_settings: _EdgeThresholdSettings,
    ) -> np.ndarray:
        return cv2.Canny(
            gray_image,
            threshold1=threshold_settings.weak_threshold,
            threshold2=threshold_settings.strong_threshold,
            L2gradient=True,
        )


def _create_edge_contour_renderer_backend() -> Any:
    return _VpiCudaEdgeContourRenderer()


def _format_operator_state_for_log(state: PreviewOperatorState) -> str:
    return (
        f"mode={state.mode} "
        f"brightness={state.brightness:.2f} "
        f"gain={state.gain:.2f} "
        f"edge_threshold={state.edge_threshold:.2f}"
    )


def _lerp(start: float, end: float, normalized_value: float) -> float:
    clamped_normalized_value = _clamp_float(normalized_value, 0.0, 1.0)
    return start + ((end - start) * clamped_normalized_value)


def _resolve_preview_single_eye_measurement_eye() -> str | None:
    raw_value = os.environ.get(PREVIEW_SINGLE_EYE_ENV_VAR)
    if raw_value is None:
        return None

    normalized_value = raw_value.strip().lower()
    if normalized_value == "":
        return None

    if normalized_value in {PREVIEW_SINGLE_EYE_LEFT, PREVIEW_SINGLE_EYE_RIGHT}:
        return normalized_value

    raise ValueError(
        f"{PREVIEW_SINGLE_EYE_ENV_VAR} must be one of "
        f"{PREVIEW_SINGLE_EYE_LEFT!r} or {PREVIEW_SINGLE_EYE_RIGHT!r}; "
        f"received {raw_value!r}.",
    )


def _resolve_preview_edge_overlay_scope() -> str:
    raw_value = os.environ.get(PREVIEW_EDGE_OVERLAY_SCOPE_ENV_VAR)
    if raw_value is None:
        return PREVIEW_EDGE_OVERLAY_SCOPE_STEREO

    normalized_value = raw_value.strip().lower()
    if normalized_value == "":
        return PREVIEW_EDGE_OVERLAY_SCOPE_STEREO
    if normalized_value in SUPPORTED_PREVIEW_EDGE_OVERLAY_SCOPES:
        return normalized_value

    raise ValueError(
        f"{PREVIEW_EDGE_OVERLAY_SCOPE_ENV_VAR} must be one of "
        f"{sorted(SUPPORTED_PREVIEW_EDGE_OVERLAY_SCOPES)!r}; "
        f"received {raw_value!r}."
    )


def _resolve_preview_output_settings(
    *,
    width: int,
    height: int,
    configured_jpeg_quality: int,
    low_latency_mode_enabled: bool,
) -> tuple[int, int, int]:
    max_width = _resolve_optional_positive_int_env(PREVIEW_MAX_WIDTH_ENV_VAR)
    max_height = _resolve_optional_positive_int_env(PREVIEW_MAX_HEIGHT_ENV_VAR)
    if low_latency_mode_enabled:
        if max_width is None:
            max_width = PREVIEW_LOW_LATENCY_DEFAULT_MAX_WIDTH
        if max_height is None:
            max_height = PREVIEW_LOW_LATENCY_DEFAULT_MAX_HEIGHT
    scale_candidates = [1.0]
    if max_width is not None and max_width > 0:
        scale_candidates.append(min(1.0, max_width / max(1, width)))
    if max_height is not None and max_height > 0:
        scale_candidates.append(min(1.0, max_height / max(1, height)))
    scale_factor = min(scale_candidates)
    resolved_width = width
    resolved_height = height
    if scale_factor < 1.0:
        resolved_width = _round_down_even(max(2, int(width * scale_factor)))
        resolved_height = _round_down_even(max(2, int(height * scale_factor)))
    jpeg_quality = _resolve_optional_int_env(PREVIEW_JPEG_QUALITY_ENV_VAR)
    if jpeg_quality is None:
        jpeg_quality = (
            PREVIEW_LOW_LATENCY_DEFAULT_JPEG_QUALITY
            if low_latency_mode_enabled
            else configured_jpeg_quality
        )
    jpeg_quality = max(25, min(95, int(jpeg_quality)))
    return (resolved_width, resolved_height, jpeg_quality)


def _resolve_preview_stage_probe(*, logger: Any) -> _PreviewStageProbe | None:
    if not _env_var_enabled(PREVIEW_STAGE_PROBE_ENABLED_ENV_VAR):
        return None

    target_frames = _resolve_positive_int_env(
        PREVIEW_STAGE_PROBE_TARGET_FRAMES_ENV_VAR,
        default_value=PREVIEW_STAGE_PROBE_DEFAULT_TARGET_FRAMES,
    )
    summary_path_value = os.environ.get(PREVIEW_STAGE_PROBE_SUMMARY_PATH_ENV_VAR)
    if summary_path_value is None or summary_path_value.strip() == "":
        raise ValueError(
            f"{PREVIEW_STAGE_PROBE_SUMMARY_PATH_ENV_VAR} must be provided when "
            f"{PREVIEW_STAGE_PROBE_ENABLED_ENV_VAR} is enabled."
        )

    summary_path = Path(summary_path_value).expanduser()
    logger.info(
        "Jetson preview stage probe enabled: target_frames=%s summary_path=%s",
        target_frames,
        summary_path,
    )
    return _PreviewStageProbe(
        logger=logger,
        config=_PreviewStageProbeConfig(
            target_frames=target_frames,
            summary_path=summary_path,
        ),
    )


def _env_var_enabled(env_var_name: str) -> bool:
    raw_value = os.environ.get(env_var_name)
    if raw_value is None:
        return False

    normalized_value = raw_value.strip().lower()
    return normalized_value not in {"", "0", "false", "no", "off"}


def _load_preview_gst_bindings() -> Any:
    try:
        import gi  # type: ignore

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst  # type: ignore
    except Exception as error:  # pragma: no cover - environment-dependent
        raise RuntimeError(
            "PyGObject Gst bindings are required for preview capture-PTS debug mode."
        ) from error

    Gst.init(None)
    return Gst


def _list_preview_publisher_processes(
    *, exclude_pid: int | None = None
) -> list[_PreviewPublisherProcessInfo]:
    result = subprocess.run(
        ["ps", "-eo", "pid=,ppid=,args="],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []

    candidates: list[_PreviewPublisherProcessInfo] = []
    for line in result.stdout.splitlines():
        stripped_line = line.strip()
        if not stripped_line:
            continue

        parts = stripped_line.split(None, 2)
        if len(parts) != 3:
            continue

        pid_text, ppid_text, command_text = parts
        try:
            pid = int(pid_text)
            ppid = int(ppid_text)
        except ValueError:
            continue
        if exclude_pid is not None and pid == exclude_pid:
            continue
        if "app.py" not in command_text or PREVIEW_PUBLISHER_MODE not in command_text:
            continue

        try:
            tokens = shlex.split(command_text)
        except ValueError:
            continue
        if len(tokens) < 2:
            continue
        executable_name = Path(tokens[0]).name.lower()
        script_name = Path(tokens[1]).name.lower()
        if not executable_name.startswith("python"):
            continue
        if script_name != "app.py":
            continue

        if "--mode" not in tokens:
            continue
        mode_index = tokens.index("--mode")
        if mode_index + 1 >= len(tokens) or tokens[mode_index + 1] != PREVIEW_PUBLISHER_MODE:
            continue

        candidates.append(
            _PreviewPublisherProcessInfo(
                pid=pid,
                ppid=ppid,
                command_text=command_text,
            )
        )

    candidates.sort(key=lambda candidate: candidate.pid)
    return candidates


def _terminate_preview_publisher_process(
    process_info: _PreviewPublisherProcessInfo,
    *,
    logger: Any,
    shutdown_grace_seconds: float,
) -> None:
    child_pids = _list_direct_child_pids(process_info.pid)
    logger.warning(
        "Stopping older preview publisher instance pid=%s ppid=%s children=%s",
        process_info.pid,
        process_info.ppid,
        ",".join(str(pid) for pid in child_pids) if child_pids else "none",
    )

    _send_signal_if_running(process_info.pid, signal.SIGINT)
    if _wait_for_processes_to_exit(
        [process_info.pid, *child_pids],
        timeout_seconds=max(0.5, shutdown_grace_seconds),
    ):
        return

    for sig in (signal.SIGTERM, signal.SIGKILL):
        _send_signal_if_running(process_info.pid, sig)
        for child_pid in child_pids:
            _send_signal_if_running(child_pid, sig)
        if _wait_for_processes_to_exit(
            [process_info.pid, *child_pids],
            timeout_seconds=1.0 if sig == signal.SIGTERM else 0.5,
        ):
            return

    remaining_pids = [
        pid for pid in [process_info.pid, *child_pids] if _process_is_running(pid)
    ]
    if remaining_pids:
        logger.warning(
            "Preview publisher cleanup left running process(es): %s",
            ",".join(str(pid) for pid in remaining_pids),
        )


def _list_direct_child_pids(parent_pid: int) -> list[int]:
    result = subprocess.run(
        ["ps", "-o", "pid=", "--ppid", str(parent_pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []

    child_pids: list[int] = []
    for line in result.stdout.splitlines():
        stripped_line = line.strip()
        if not stripped_line:
            continue
        try:
            child_pids.append(int(stripped_line))
        except ValueError:
            continue
    return child_pids


def _send_signal_if_running(pid: int, sig: signal.Signals) -> None:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return
    except PermissionError:
        return

    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        return
    except PermissionError:
        return


def _wait_for_processes_to_exit(pids: list[int], *, timeout_seconds: float) -> bool:
    deadline = time.monotonic() + max(0.1, timeout_seconds)
    while time.monotonic() < deadline:
        if not any(_process_is_running(pid) for pid in pids):
            return True
        time.sleep(0.1)
    return not any(_process_is_running(pid) for pid in pids)


def _process_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _resolve_positive_int_env(env_var_name: str, *, default_value: int) -> int:
    raw_value = os.environ.get(env_var_name)
    if raw_value is None or raw_value.strip() == "":
        return default_value

    try:
        resolved_value = int(raw_value.strip())
    except ValueError as error:
        raise ValueError(f"{env_var_name} must be an integer.") from error

    if resolved_value <= 0:
        raise ValueError(f"{env_var_name} must be greater than zero.")

    return resolved_value


def _resolve_optional_positive_int_env(env_var_name: str) -> int | None:
    raw_value = os.environ.get(env_var_name)
    if raw_value is None or raw_value.strip() == "":
        return None
    try:
        resolved_value = int(raw_value.strip())
    except ValueError as error:
        raise ValueError(f"{env_var_name} must be an integer.") from error
    if resolved_value <= 0:
        raise ValueError(f"{env_var_name} must be greater than zero.")
    return resolved_value


def _resolve_optional_int_env(env_var_name: str) -> int | None:
    raw_value = os.environ.get(env_var_name)
    if raw_value is None or raw_value.strip() == "":
        return None
    try:
        return int(raw_value.strip())
    except ValueError as error:
        raise ValueError(f"{env_var_name} must be an integer.") from error


def _round_down_even(value: int) -> int:
    if value <= 2:
        return 2
    return value if value % 2 == 0 else value - 1


def _summarize_event_cadence(timestamps_ns: list[int]) -> dict[str, Any]:
    ordered_timestamps = [value for value in timestamps_ns if value > 0]
    interval_ns_values = [
        ordered_timestamps[index] - ordered_timestamps[index - 1]
        for index in range(1, len(ordered_timestamps))
        if ordered_timestamps[index] > ordered_timestamps[index - 1]
    ]
    cadence_summary = {
        "eventCount": len(ordered_timestamps),
        "achievedFpsAvg": None,
        "intervalMs": None,
        "stallCountOver50ms": 0,
        "stallCountOver75ms": 0,
    }
    if not interval_ns_values:
        return cadence_summary

    average_interval_ns = sum(interval_ns_values) / len(interval_ns_values)
    cadence_summary["achievedFpsAvg"] = _round_number(
        1_000_000_000 / average_interval_ns
    )
    cadence_summary["intervalMs"] = _summarize_ns_durations(interval_ns_values)
    cadence_summary["stallCountOver50ms"] = sum(
        1 for value in interval_ns_values if value > 50_000_000
    )
    cadence_summary["stallCountOver75ms"] = sum(
        1 for value in interval_ns_values if value > 75_000_000
    )
    return cadence_summary


def _summarize_ns_durations(values_ns: list[int]) -> dict[str, Any] | None:
    duration_values_ms = [
        value / 1_000_000 for value in values_ns if isinstance(value, (int, float))
    ]
    return _summarize_float_values(duration_values_ms)


def _summarize_int_sequence(values: list[int]) -> dict[str, Any] | None:
    ordered_values = [value for value in values if isinstance(value, int) and value >= 0]
    if not ordered_values:
        return None

    skipped_values = 0
    gap_events = 0
    for index in range(1, len(ordered_values)):
        gap = ordered_values[index] - ordered_values[index - 1]
        if gap > 1:
            skipped_values += gap - 1
            gap_events += 1

    return {
        "count": len(ordered_values),
        "first": ordered_values[0],
        "last": ordered_values[-1],
        "skippedCount": skipped_values,
        "gapEvents": gap_events,
    }


def _summarize_float_values(values: list[float]) -> dict[str, Any] | None:
    ordered_values = sorted(value for value in values if value >= 0)
    if not ordered_values:
        return None

    value_count = len(ordered_values)

    def percentile(fraction: float) -> float:
        index = min(
            value_count - 1,
            max(0, int((value_count * fraction) + 0.999999) - 1),
        )
        return ordered_values[index]

    average_value = sum(ordered_values) / value_count
    return {
        "count": value_count,
        "min": _round_number(ordered_values[0]),
        "p50": _round_number(percentile(0.50)),
        "p95": _round_number(percentile(0.95)),
        "p99": _round_number(percentile(0.99)),
        "max": _round_number(ordered_values[-1]),
        "avg": _round_number(average_value),
    }


def _round_number(value: float) -> float:
    return round(float(value), 2)


def _gst_element_available(*, gst_inspect_binary: str, element_name: str) -> bool:
    try:
        result = subprocess.run(
            [gst_inspect_binary, element_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=GST_INSPECT_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _read_process_stderr_snapshot(process: subprocess.Popen[bytes]) -> str:
    if process.stderr is None:
        return ""

    try:
        stderr_bytes = process.stderr.read()
    except OSError:
        return ""

    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
    return " ".join(stderr_text.split())


def _build_shared_memory_config(
    *,
    path_value: str | None,
    slot_count: int | None,
    slot_size_bytes: int | None,
) -> PreviewSharedMemoryConfig | None:
    if path_value is None:
        if slot_count is not None or slot_size_bytes is not None:
            raise ValueError(
                "preview shared memory slot settings require --preview-shm-path.",
            )
        return None

    if slot_count is None or slot_size_bytes is None:
        raise ValueError(
            "preview shared memory transport requires path, slot_count, and slot_size_bytes.",
        )

    if slot_count < 2:
        raise ValueError("preview shared memory slot_count must be at least 2.")
    if slot_size_bytes <= 0:
        raise ValueError("preview shared memory slot_size_bytes must be greater than zero.")

    return PreviewSharedMemoryConfig(
        path=Path(path_value).expanduser().resolve(),
        slot_count=slot_count,
        slot_size_bytes=slot_size_bytes,
    )
