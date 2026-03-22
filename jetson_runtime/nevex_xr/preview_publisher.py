from __future__ import annotations

import json
import os
import platform
import shlex
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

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
PREVIEW_SINGLE_EYE_TEE_NAME = "previewsingleeye"
PREVIEW_STAGE_PROBE_ENABLED_ENV_VAR = "NEVEX_XR_PREVIEW_STAGE_PROBE"
PREVIEW_STAGE_PROBE_TARGET_FRAMES_ENV_VAR = "NEVEX_XR_PREVIEW_STAGE_PROBE_TARGET_FRAMES"
PREVIEW_STAGE_PROBE_SUMMARY_PATH_ENV_VAR = "NEVEX_XR_PREVIEW_STAGE_PROBE_SUMMARY_PATH"
PREVIEW_STAGE_PROBE_DEFAULT_TARGET_FRAMES = 600
PREVIEW_EMITTER_MIN_WAIT_SECONDS = 0.001
PREVIEW_TIMING_DEBUG_ENV_VAR = "NEVEX_XR_PREVIEW_TIMING_DEBUG"
PREVIEW_CAPTURE_PTS_DEBUG_ENV_VAR = "NEVEX_XR_PREVIEW_CAPTURE_PTS_DEBUG"
PREVIEW_CAPTURE_PTS_SOURCE_UNAVAILABLE = (
    "unavailable_current_gst_launch_fdsink_preview_path"
)
PREVIEW_CAPTURE_PTS_SOURCE_GSTREAMER_PTS = "gstreamer_buffer_pts_clock_mapped_ms"
PREVIEW_CAPTURE_PTS_SOURCE_GSTREAMER_DTS = "gstreamer_buffer_dts_clock_mapped_ms"
PREVIEW_APPSINK_PULL_TIMEOUT_SECONDS = 0.25
PREVIEW_LEFT_APPSINK_NAME = "previewleftsink"
PREVIEW_RIGHT_APPSINK_NAME = "previewrightsink"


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
        self.state_lock = threading.Lock()

        self.pipeline_process: subprocess.Popen[bytes] | None = None
        self.left_stream_fd: int | None = None
        self.right_stream_fd: int | None = None
        self.gst = None
        self.gst_pipeline = None
        self.gst_bus = None
        self.left_appsink = None
        self.right_appsink = None
        self.threads: list[threading.Thread] = []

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
        self.single_eye_measurement_eye = _resolve_preview_single_eye_measurement_eye()
        self.stage_probe = _resolve_preview_stage_probe(logger=self.logger)
        self.capture_pts_debug_enabled = _env_var_enabled(
            PREVIEW_CAPTURE_PTS_DEBUG_ENV_VAR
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

    def run(self) -> int:
        if platform.system() != "Linux":
            self.logger.error("Preview publisher requires Linux. Current host: %s", platform.system())
            return 1

        self._emit_status("starting", "Starting Jetson preview publisher.")
        try:
            self._cleanup_conflicting_preview_publishers()
            if self.shared_memory_writer is not None:
                self.shared_memory_writer.open()
            if self.capture_pts_debug_enabled:
                self._start_appsink_pipeline()
            else:
                self._start_pipeline_process()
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
        self.stop_event.set()
        with self.eye_condition:
            self.eye_condition.notify_all()
        with self.pair_condition:
            self.pair_condition.notify_all()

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

        if self.gst_pipeline is not None and self.gst is not None:
            try:
                self.gst_pipeline.set_state(self.gst.State.NULL)
            except Exception:
                pass
        self.gst_pipeline = None
        self.gst_bus = None
        self.left_appsink = None
        self.right_appsink = None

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
        self._start_thread("preview-pairer", self._pair_frames_loop)
        self._start_thread("preview-emitter", self._emit_frames_loop)
        if self.pipeline_process is not None:
            self._start_thread("preview-stderr", self._stream_pipeline_stderr)

    def _start_thread(self, name: str, target, *args) -> None:
        thread = threading.Thread(target=target, args=args, name=name, daemon=True)
        thread.start()
        self.threads.append(thread)

    def _build_publisher_command(self, left_fd: int, right_fd: int) -> list[str]:
        caps = (
            "video/x-raw(memory:NVMM),"
            f"width={self.config.camera.width},"
            f"height={self.config.camera.height},"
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
            f"quality={self.config.output.preview_jpeg_quality}",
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
            f"quality={self.config.output.preview_jpeg_quality}",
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
            f"quality={self.config.output.preview_jpeg_quality}",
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
                        self._record_eye_frame(
                            eye,
                            jpeg_bytes,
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
                self._record_eye_frame(
                    eye,
                    jpeg_bytes,
                    read_completed_at_ns=read_completed_at_ns,
                    parsed_at_ns=time.monotonic_ns(),
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                )
        except Exception as error:
            if not self.stop_event.is_set():
                self._set_fatal_error(f"{eye} preview appsink reader failed: {error}")

    def _record_eye_frame(
        self,
        eye: str,
        jpeg_bytes: bytes,
        *,
        read_completed_at_ns: int | None = None,
        parsed_at_ns: int | None = None,
        capture_pts_ms: int | None = None,
        capture_pts_source: str | None = None,
    ) -> None:
        received_at_ms = int(time.time() * 1000)
        recorded_at_ns = time.monotonic_ns()
        eye_frame: _EyeFrame
        with self.eye_condition:
            if eye == "left":
                self.left_sequence_id += 1
                eye_frame = _EyeFrame(
                    eye="left",
                    sequence_id=self.left_sequence_id,
                    received_at_ms=received_at_ms,
                    jpeg_bytes=jpeg_bytes,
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
                    received_at_ms=received_at_ms,
                    jpeg_bytes=jpeg_bytes,
                    read_completed_at_ns=read_completed_at_ns,
                    parsed_at_ns=parsed_at_ns,
                    recorded_at_ns=recorded_at_ns,
                    capture_pts_ms=capture_pts_ms,
                    capture_pts_source=capture_pts_source,
                )
                self.latest_right_frame = eye_frame
            self.eye_condition.notify_all()
        if self.stage_probe is not None:
            self.stage_probe.record_eye_frame(eye_frame)

    def _pair_frames_loop(self) -> None:
        while not self.stop_event.is_set():
            with self.eye_condition:
                paired_ready = self.eye_condition.wait_for(
                    lambda: self.stop_event.is_set()
                    or self.fatal_error_message is not None
                    or (
                        self.latest_left_frame is not None
                        and self.latest_right_frame is not None
                        and self.left_sequence_id > self.last_paired_left_sequence_id
                        and self.right_sequence_id > self.last_paired_right_sequence_id
                    ),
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
                self._emit_status(
                    "degraded",
                    (
                        "Jetson preview publisher is waiting for a fresh synchronized frame pair. "
                        f"age_ms={int(last_pair_age_seconds * 1000)}"
                    ),
                )

    def _emit_frame(self, pair: _PairedPreviewFrame) -> _PreviewFrameEmitTiming:
        emit_started_at_ns = time.monotonic_ns()
        left_metadata = self._build_eye_metadata(pair.left)
        right_metadata = self._build_eye_metadata(pair.right)
        if self.shared_memory_writer is not None and self.shared_memory_config is not None:
            shared_memory_write_started_at_ns = time.monotonic_ns()
            shared_memory_metadata = self.shared_memory_writer.write_paired_frame(
                frame_id=pair.frame_id,
                timestamp_ms=pair.timestamp_ms,
                left_jpeg_bytes=pair.left.jpeg_bytes,
                right_jpeg_bytes=pair.right.jpeg_bytes,
            )
            shared_memory_write_completed_at_ns = time.monotonic_ns()
            published_at_ms = int(time.time() * 1000)
            header = PreviewPublisherFrameHeader(
                event_type=PREVIEW_FRAME_EVENT_TYPE,
                mode=PREVIEW_PUBLISHER_MODE,
                transport_mode="shared_memory",
                frame_id=pair.frame_id,
                timestamp_ms=pair.timestamp_ms,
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
                    self._build_frame_header_payload(header, pair)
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
            frame_id=pair.frame_id,
            timestamp_ms=pair.timestamp_ms,
            published_at_ms=published_at_ms,
            profile_name=self.config.active_profile.name,
            publish_fps=self.publish_fps,
            left=left_metadata,
            right=right_metadata,
        )
        frame_transport_write_started_at_ns = time.monotonic_ns()
        self._write_message(
            encode_frame_message(
                header_payload=self._build_frame_header_payload(header, pair),
                left_jpeg_bytes=pair.left.jpeg_bytes,
                right_jpeg_bytes=pair.right.jpeg_bytes,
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
            image_width=self.config.camera.width,
            image_height=self.config.camera.height,
            byte_size=len(eye_frame.jpeg_bytes),
        )

    def _build_frame_header_payload(
        self,
        header: PreviewPublisherFrameHeader,
        pair: _PairedPreviewFrame,
    ) -> dict[str, Any]:
        payload = header.to_dict()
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

    def _start_appsink_pipeline(self) -> None:
        self.gst = _load_preview_gst_bindings()
        pipeline_description = self._build_appsink_pipeline_description()
        self.logger.info(
            "Jetson preview appsink debug pipeline: %s",
            pipeline_description,
        )
        try:
            self.gst_pipeline = self.gst.parse_launch(pipeline_description)
        except Exception as error:
            raise RuntimeError(
                f"Could not create the Jetson preview appsink pipeline: {error}"
            ) from error
        self.gst_bus = self.gst_pipeline.get_bus()
        self.left_appsink = self.gst_pipeline.get_by_name(PREVIEW_LEFT_APPSINK_NAME)
        self.right_appsink = self.gst_pipeline.get_by_name(PREVIEW_RIGHT_APPSINK_NAME)
        if self.left_appsink is None or self.right_appsink is None:
            raise RuntimeError("Jetson preview appsink pipeline is missing one or more eye sinks.")

        for appsink in (self.left_appsink, self.right_appsink):
            appsink.set_property("emit-signals", False)
            appsink.set_property("sync", False)
            appsink.set_property("max-buffers", 1)
            appsink.set_property("drop", True)
            if appsink.find_property("wait-on-eos") is not None:
                appsink.set_property("wait-on-eos", False)
            if appsink.find_property("enable-last-sample") is not None:
                appsink.set_property("enable-last-sample", False)

        state_change = self.gst_pipeline.set_state(self.gst.State.PLAYING)
        if state_change == self.gst.StateChangeReturn.FAILURE:
            raise RuntimeError("Jetson preview appsink pipeline failed to enter PLAYING state.")

        startup_deadline = time.monotonic() + PREVIEW_PIPELINE_STARTUP_PROBE_SECONDS
        while time.monotonic() < startup_deadline and not self.stop_event.is_set():
            self._poll_appsink_pipeline_bus(timeout_seconds=0.1)
            if self.fatal_error_message is not None:
                raise RuntimeError(self.fatal_error_message)

    def _build_appsink_pipeline_description(self) -> str:
        caps = (
            "video/x-raw(memory:NVMM),"
            f"width={self.config.camera.width},"
            f"height={self.config.camera.height},"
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
            f"quality={self.config.output.preview_jpeg_quality}",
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
            f"quality={self.config.output.preview_jpeg_quality}",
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

    def _build_single_eye_mirrored_appsink_pipeline_tokens(self, *, caps: str) -> list[str]:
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
            f"quality={self.config.output.preview_jpeg_quality}",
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
        self._write_message(encode_status_message(event.to_dict()))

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
        self.stop_event.set()
        with self.eye_condition:
            self.eye_condition.notify_all()
        with self.pair_condition:
            self.pair_condition.notify_all()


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
