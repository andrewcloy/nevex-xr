# jetson_camera_probe

Minimal standalone CLI tool to answer one question:

"Can this camera produce a real frame right now?"

This project is intentionally separate from the XR app, sender, and preview runtime.

## Files

- `probe.py`: scans `/dev/video*`, opens each device with OpenCV V4L2, and tries to read one frame
- `test.jpg`: written only if at least one device successfully delivers a frame

## Run

From inside this folder:

```bash
python3 probe.py
```

## What the script does

1. Lists every `/dev/video*` device it can find
2. Tries to open each device with `cv2.VideoCapture(..., cv2.CAP_V4L2)`
3. If open succeeds, tries one `read()`
4. Prints a clear status for each device

## Output meanings

### `STATUS: DEVICE_EXISTS_BUT_CANNOT_OPEN`

The device node exists, but OpenCV could not open it through the V4L2 path.

Meaning:
- the camera may not be initialized correctly
- the driver may be present but not usable
- the device path may exist without a working frame source

### `STATUS: DEVICE_OPENS_BUT_CANNOT_READ_FRAMES`

OpenCV opened the device, but `read()` did not return a real frame.

Meaning:
- the device is present enough to open
- but no frame data is flowing right now
- this is the clearest "camera is not actually producing frames" state

### `STATUS: DEVICE_SUCCESSFULLY_DELIVERS_A_FRAME`

The device opened and returned a real frame.

Meaning:
- the V4L2 video path is working for that device right now
- frame shape and dtype are printed
- the first successful frame is also saved as `test.jpg`

### `FINAL RESULT: NO_DEVICE_DELIVERED_A_REAL_FRAME`

No enumerated video device returned a usable frame.

### `FINAL RESULT: AT_LEAST_ONE_DEVICE_DELIVERED_A_REAL_FRAME`

At least one video device returned a real frame successfully.

## Interpreting "no frame" vs "frame success"

- "No frame" means the device may enumerate or even open, but video data is not arriving.
- "Frame success" means the camera produced a real image buffer that OpenCV could read immediately.

If your goal is proving the camera is alive on the video data path, only `DEVICE_SUCCESSFULLY_DELIVERS_A_FRAME` counts as success.
