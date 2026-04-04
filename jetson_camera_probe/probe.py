#!/usr/bin/env python3

from __future__ import annotations

import glob
import re
import sys
from pathlib import Path


def parse_device_index(device_path: str) -> int | None:
    match = re.search(r"(\d+)$", device_path)
    if match is None:
        return None
    return int(match.group(1))


def sort_key(device_path: str) -> tuple[int, str]:
    index = parse_device_index(device_path)
    return (index if index is not None else 10**9, device_path)


def safe_backend_name(capture, cv2_module) -> str:
    try:
        return capture.getBackendName()
    except cv2_module.error as error:
        return f"unavailable ({error})"
    except Exception as error:  # pragma: no cover - defensive only
        return f"unavailable ({error})"


def list_video_devices() -> list[str]:
    return sorted(glob.glob("/dev/video*"), key=sort_key)


def probe_device(device_path: str, cv2_module, save_path: Path, allow_save: bool) -> tuple[bool, bool]:
    device_index = parse_device_index(device_path)
    backend_flag = getattr(cv2_module, "CAP_V4L2", None)

    print("=" * 80)
    print(f"Device path: {device_path}")
    print(f"Device index: {device_index if device_index is not None else 'unknown'}")
    print(f"Requested backend: {'cv2.CAP_V4L2' if backend_flag is not None else 'missing'}")

    if backend_flag is None:
        print("STATUS: OPENCV_MISSING_CAP_V4L2")
        print("DETAIL: This OpenCV build does not expose cv2.CAP_V4L2.")
        return False, False

    capture = None
    try:
        capture = cv2_module.VideoCapture(device_path, backend_flag)
    except cv2_module.error as error:
        print("STATUS: DEVICE_EXISTS_BUT_CANNOT_OPEN")
        print(f"DETAIL: cv2.VideoCapture raised cv2.error during open(): {error}")
        return False, False
    except Exception as error:  # pragma: no cover - defensive only
        print("STATUS: DEVICE_EXISTS_BUT_CANNOT_OPEN")
        print(f"DETAIL: open() raised unexpected exception: {error}")
        return False, False

    try:
        opened = capture.isOpened()
        print(f"open(): {'success' if opened else 'failure'}")
        print(f"Backend used: {safe_backend_name(capture, cv2_module)}")

        if not opened:
            print("STATUS: DEVICE_EXISTS_BUT_CANNOT_OPEN")
            print("DETAIL: Device node exists, but VideoCapture did not open it.")
            return False, False

        print("Attempting single frame read()...")
        try:
            read_ok, frame = capture.read()
        except cv2_module.error as error:
            print("STATUS: DEVICE_OPENS_BUT_CANNOT_READ_FRAMES")
            print(f"DETAIL: read() raised cv2.error: {error}")
            return True, False
        except Exception as error:  # pragma: no cover - defensive only
            print("STATUS: DEVICE_OPENS_BUT_CANNOT_READ_FRAMES")
            print(f"DETAIL: read() raised unexpected exception: {error}")
            return True, False

        if not read_ok:
            print("STATUS: DEVICE_OPENS_BUT_CANNOT_READ_FRAMES")
            print("DETAIL: read() returned False.")
            return True, False

        if frame is None:
            print("STATUS: DEVICE_OPENS_BUT_CANNOT_READ_FRAMES")
            print("DETAIL: read() returned True but frame is None.")
            return True, False

        print("STATUS: DEVICE_SUCCESSFULLY_DELIVERS_A_FRAME")
        print(f"Frame shape: {frame.shape}")
        print(f"Frame dtype: {frame.dtype}")

        if allow_save:
            try:
                saved = cv2_module.imwrite(str(save_path), frame)
            except cv2_module.error as error:
                print(f"DETAIL: Failed to save first frame to {save_path}: {error}")
            else:
                if saved:
                    print(f"Saved first successful frame to: {save_path}")
                else:
                    print(f"DETAIL: cv2.imwrite returned False for: {save_path}")

        return True, True
    finally:
        if capture is not None:
            capture.release()


def main() -> int:
    try:
        import cv2
    except Exception as error:
        print("ERROR: Failed to import cv2.")
        print(f"DETAIL: {error}")
        return 2

    print("jetson_camera_probe")
    print(f"OpenCV version: {cv2.__version__}")

    devices = list_video_devices()
    print()
    print("Detected video devices:")
    if not devices:
        print("  none")
        print()
        print("RESULT: NO_VIDEO_DEVICES_FOUND")
        return 1

    for device_path in devices:
        print(f"  {device_path}")

    save_path = Path(__file__).resolve().parent / "test.jpg"
    opened_count = 0
    success_count = 0
    saved_first_frame = False

    for device_path in devices:
        opened, delivered_frame = probe_device(
            device_path=device_path,
            cv2_module=cv2,
            save_path=save_path,
            allow_save=not saved_first_frame,
        )
        if opened:
            opened_count += 1
        if delivered_frame:
            success_count += 1
            saved_first_frame = True

    print("=" * 80)
    print("Summary")
    print(f"Devices found: {len(devices)}")
    print(f"Devices opened: {opened_count}")
    print(f"Devices delivering frames: {success_count}")

    if success_count > 0:
        print("FINAL RESULT: AT_LEAST_ONE_DEVICE_DELIVERED_A_REAL_FRAME")
        return 0

    print("FINAL RESULT: NO_DEVICE_DELIVERED_A_REAL_FRAME")
    return 1


if __name__ == "__main__":
    sys.exit(main())
