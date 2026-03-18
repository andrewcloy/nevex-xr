from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
import shlex
import subprocess
import time

import cv2
import numpy as np

from .preview_shared_memory import (
    PREVIEW_SHM_SLOT_HEADER_SIZE,
    PREVIEW_SHM_SLOT_HEADER_STRUCT,
    PREVIEW_SHM_SLOT_MAGIC,
    PREVIEW_SHM_SLOT_STATE_READY,
    PREVIEW_SHM_SLOT_VERSION,
)

@dataclass(frozen=True)
class PreviewPublisherRuntimeConfig:
    pid: int
    shared_memory_path: Path
    slot_count: int
    slot_size_bytes: int

    @property
    def source_session_id(self) -> str:
        return f"preview-publisher-{self.pid}-{self.shared_memory_path.name}"


@dataclass(frozen=True)
class PreviewSharedMemoryFrame:
    source_session_id: str
    publisher_pid: int
    eye: str
    frame_id: int
    timestamp_ms: int
    monotonic_timestamp_ns: int
    image_width: int
    image_height: int
    image_bgr: np.ndarray


@dataclass(frozen=True)
class _PreviewSharedMemorySlotHeader:
    slot_index: int
    slot_offset: int
    generation: int
    frame_id: int
    timestamp_ms: int
    left_byte_size: int
    right_byte_size: int
    payload_byte_size: int


def discover_preview_publisher_runtime() -> PreviewPublisherRuntimeConfig | None:
    result = subprocess.run(
        ["ps", "-eo", "pid,args"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None

    candidates: list[PreviewPublisherRuntimeConfig] = []
    for line in result.stdout.splitlines():
        stripped_line = line.strip()
        if not stripped_line:
            continue
        parts = stripped_line.split(None, 1)
        if len(parts) != 2:
            continue
        pid_text, command_text = parts
        if "app.py" not in command_text or "stereo-preview-publisher" not in command_text:
            continue
        runtime_config = _parse_preview_publisher_command(
            pid_text=pid_text,
            command_text=command_text,
        )
        if runtime_config is not None:
            candidates.append(runtime_config)

    if not candidates:
        return None
    candidates.sort(key=lambda candidate: candidate.pid, reverse=True)
    return candidates[0]


def estimate_monotonic_timestamp_ns_from_wall_clock(timestamp_ms: int) -> int:
    wall_time_ms = int(time.time() * 1000)
    monotonic_now_ns = time.monotonic_ns()
    wall_age_ms = max(0, wall_time_ms - timestamp_ms)
    return max(0, monotonic_now_ns - (wall_age_ms * 1_000_000))


class PreviewSharedMemoryReader:
    def __init__(self) -> None:
        self.runtime_config: PreviewPublisherRuntimeConfig | None = None
        self.file_descriptor: int | None = None
        self.last_seen_generation: int | None = None
        self.last_seen_frame_id: int | None = None

    def close(self) -> None:
        if self.file_descriptor is not None:
            os.close(self.file_descriptor)
            self.file_descriptor = None
        self.runtime_config = None
        self.last_seen_generation = None
        self.last_seen_frame_id = None

    def update_runtime_config(
        self,
        runtime_config: PreviewPublisherRuntimeConfig | None,
    ) -> None:
        if runtime_config is None:
            self.close()
            return

        if self.runtime_config == runtime_config and self.file_descriptor is not None:
            return

        self.close()
        self.file_descriptor = os.open(runtime_config.shared_memory_path, os.O_RDONLY)
        self.runtime_config = runtime_config

    def read_latest_frame(self, *, eye: str = "left") -> PreviewSharedMemoryFrame | None:
        if eye not in {"left", "right"}:
            raise ValueError("eye must be 'left' or 'right'.")
        if self.runtime_config is None or self.file_descriptor is None:
            return None

        latest_slot_header = self._read_latest_ready_slot_header()
        if latest_slot_header is None:
            return None
        if (
            latest_slot_header.generation == self.last_seen_generation
            and latest_slot_header.frame_id == self.last_seen_frame_id
        ):
            return None

        slot_header_before = self._read_slot_header(latest_slot_header.slot_index)
        if slot_header_before is None:
            return None
        payload_bytes = self._read_exact(
            latest_slot_header.slot_offset + PREVIEW_SHM_SLOT_HEADER_SIZE,
            latest_slot_header.payload_byte_size,
        )
        slot_header_after = self._read_slot_header(latest_slot_header.slot_index)
        if slot_header_after is None:
            return None
        if (
            slot_header_before.generation != slot_header_after.generation
            or slot_header_before.frame_id != slot_header_after.frame_id
            or slot_header_before.left_byte_size != slot_header_after.left_byte_size
            or slot_header_before.right_byte_size != slot_header_after.right_byte_size
        ):
            raise RuntimeError("Preview shared-memory slot changed while being read.")

        left_end_offset = slot_header_before.left_byte_size
        if eye == "left":
            eye_bytes = payload_bytes[:left_end_offset]
        else:
            eye_bytes = payload_bytes[left_end_offset:]
        image_bgr = cv2.imdecode(np.frombuffer(eye_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image_bgr is None:
            raise RuntimeError("Could not decode preview JPEG bytes from shared memory.")

        self.last_seen_generation = slot_header_before.generation
        self.last_seen_frame_id = slot_header_before.frame_id
        return PreviewSharedMemoryFrame(
            source_session_id=self.runtime_config.source_session_id,
            publisher_pid=self.runtime_config.pid,
            eye=eye,
            frame_id=slot_header_before.frame_id,
            timestamp_ms=slot_header_before.timestamp_ms,
            monotonic_timestamp_ns=estimate_monotonic_timestamp_ns_from_wall_clock(
                slot_header_before.timestamp_ms
            ),
            image_width=int(image_bgr.shape[1]),
            image_height=int(image_bgr.shape[0]),
            image_bgr=image_bgr,
        )

    def _read_latest_ready_slot_header(self) -> _PreviewSharedMemorySlotHeader | None:
        assert self.runtime_config is not None
        latest_slot_header: _PreviewSharedMemorySlotHeader | None = None
        for slot_index in range(self.runtime_config.slot_count):
            slot_header = self._read_slot_header(slot_index)
            if slot_header is None:
                continue
            if (
                latest_slot_header is None
                or slot_header.generation > latest_slot_header.generation
            ):
                latest_slot_header = slot_header
        return latest_slot_header

    def _read_slot_header(self, slot_index: int) -> _PreviewSharedMemorySlotHeader | None:
        assert self.runtime_config is not None
        slot_offset = slot_index * self.runtime_config.slot_size_bytes
        header_bytes = self._read_exact(slot_offset, PREVIEW_SHM_SLOT_HEADER_SIZE)
        if len(header_bytes) != PREVIEW_SHM_SLOT_HEADER_SIZE:
            return None

        (
            magic,
            version,
            state,
            _reserved,
            generation,
            frame_id,
            timestamp_ms,
            left_byte_size,
            right_byte_size,
            payload_byte_size,
        ) = PREVIEW_SHM_SLOT_HEADER_STRUCT.unpack(header_bytes)
        if magic != PREVIEW_SHM_SLOT_MAGIC:
            return None
        if version != PREVIEW_SHM_SLOT_VERSION:
            return None
        if state != PREVIEW_SHM_SLOT_STATE_READY:
            return None
        if left_byte_size < 0 or right_byte_size < 0 or payload_byte_size < 0:
            return None
        if left_byte_size + right_byte_size != payload_byte_size:
            return None

        return _PreviewSharedMemorySlotHeader(
            slot_index=slot_index,
            slot_offset=slot_offset,
            generation=int(generation),
            frame_id=int(frame_id),
            timestamp_ms=int(timestamp_ms),
            left_byte_size=int(left_byte_size),
            right_byte_size=int(right_byte_size),
            payload_byte_size=int(payload_byte_size),
        )

    def _read_exact(self, offset: int, byte_count: int) -> bytes:
        assert self.file_descriptor is not None
        if byte_count <= 0:
            return b""
        payload_bytes = os.pread(self.file_descriptor, byte_count, offset)
        if len(payload_bytes) != byte_count:
            raise RuntimeError(
                "Unexpected EOF while reading preview shared-memory payload."
            )
        return payload_bytes


def _parse_preview_publisher_command(
    *,
    pid_text: str,
    command_text: str,
) -> PreviewPublisherRuntimeConfig | None:
    try:
        pid = int(pid_text)
    except ValueError:
        return None

    try:
        tokens = shlex.split(command_text)
    except ValueError:
        return None

    parsed_args: dict[str, str] = {}
    for index, token in enumerate(tokens):
        if token in {
            "--preview-shm-path",
            "--preview-shm-slot-count",
            "--preview-shm-slot-size-bytes",
        } and index + 1 < len(tokens):
            parsed_args[token] = tokens[index + 1]

    if "--mode" not in tokens:
        return None
    mode_index = tokens.index("--mode")
    if mode_index + 1 >= len(tokens) or tokens[mode_index + 1] != "stereo-preview-publisher":
        return None

    shared_memory_path_value = parsed_args.get("--preview-shm-path")
    slot_count_value = parsed_args.get("--preview-shm-slot-count")
    slot_size_value = parsed_args.get("--preview-shm-slot-size-bytes")
    if (
        shared_memory_path_value is None
        or slot_count_value is None
        or slot_size_value is None
    ):
        return None

    try:
        slot_count = int(slot_count_value)
        slot_size_bytes = int(slot_size_value)
    except ValueError:
        return None

    shared_memory_path = Path(shared_memory_path_value).expanduser()
    if not shared_memory_path.exists():
        return None

    return PreviewPublisherRuntimeConfig(
        pid=pid,
        shared_memory_path=shared_memory_path,
        slot_count=slot_count,
        slot_size_bytes=slot_size_bytes,
    )
