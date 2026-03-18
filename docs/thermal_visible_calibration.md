# Thermal-Visible Calibration Service

This service adds a separate thermal-to-visible calibration path for moving hot targets without changing the stereo sender protocol on `:8090` or the thermal stream format on `:8092`.

## Runtime Model

- Thermal detections come from the existing thermal service raw endpoint at `http://127.0.0.1:8092/thermal_raw/latest.bin`.
- Visible detections come from the existing Jetson preview publisher shared-memory output when that publisher is already active.
- The calibration service does not start a second visible capture path by default.
- If no preview publisher is active, the calibration service remains healthy and reports `waiting_for_visible_source`.
- In the current sender runtime, the preview publisher is only started after a client connects to `ws://<jetson>:8090/jetson/messages`.
- When that client disconnects and the sender tears down the provider, the preview publisher exits and the calibration service returns to `waiting_for_visible_source`.

## Detection Methods

- Thermal: hottest-region thresholding on raw16 words, blob isolation, weighted centroid.
- Visible: frame differencing on preview JPEG frames, largest motion blob selection, weighted centroid.
- Matching: nearest thermal/visible detections within the configured monotonic timestamp window.
- Transform: isotropic scale plus translation only.

## Endpoints

- `/healthz`
  - Lightweight health summary.
  - Reports `healthState`, source readiness, and whether a transform is ready.
- `/status.json`
  - Full live status.
  - Includes latest thermal detection, latest visible detection, matched sample count, source state, and latest transform if available.
- `/result.json`
  - Compact transform output for XR/tooling polling.
  - Fields: `offsetX`, `offsetY`, `scale`, `confidence`, `residualRmsePx`, `matchedSampleCount`.
- `/meta.json`
  - Static-ish metadata about source dependencies, detection methods, and output meanings.

## Health States

- `waiting_for_thermal_source`: thermal raw input is not yet producing usable detections.
- `waiting_for_visible_source`: no active preview publisher shared-memory source was discovered yet.
- `tracking`: both sources are live and detections are flowing, but no matched samples exist yet.
- `tracking` also covers the common case where the visible preview source is live but no visible motion centroid has been found yet.
- `collecting_matches`: matched samples exist, but not enough for a stable transform estimate.
- `ready`: a transform estimate is available.
- `error`: the service hit a source or runtime error.

## Operator Flow

1. Ensure the sender is listening on `:8090` and the thermal service is healthy on `:8092`.
2. Start the calibration service:

```bash
./jetson_runtime/ensure_thermal_visible_calibration_server.sh start
```

3. Check status:

```bash
./jetson_runtime/ensure_thermal_visible_calibration_server.sh status
```

4. Connect a real sender client to `ws://<jetson>:8090/jetson/messages`.
   This is the normal activation path for the existing preview publisher.
   The XR app in live mode is the preferred operator path.
   A temporary local debug client also works if you only need to hold the preview publisher up for backend validation.
5. Wait for `http://<jetson>:8094/status.json` to move from `waiting_for_visible_source` to `tracking`.
6. Move a hot hand or other hot target through the shared thermal and visible field of view.
7. Continue polling `http://<jetson>:8094/status.json` or `result.json`.
   `tracking` means the preview source is live but there are no matched detections yet.
   `collecting_matches` means detections are being paired but the solver has fewer than the required samples.
   `ready` means `result.json` contains `offsetX`, `offsetY`, `scale`, `confidence`, `residualRmsePx`, and `matchedSampleCount`.
   If the visible source drops away, `visibleSource.state` returns to `waiting_for_preview_publisher` even if `result.json` still retains the last solved transform.

## Runtime Notes

- The current sender path launches the preview publisher as a child similar to:

```bash
python3 jetson_runtime/app.py --mode stereo-preview-publisher --json --preview-publish-fps 60 --preview-shm-path /dev/shm/nevex_preview_<sender>_<session>.bin --preview-shm-slot-count 3 --preview-shm-slot-size-bytes 8388608 --profile headset_preview_720p60
```

- The calibration service discovers that process dynamically and reads the shared-memory ring buffer directly.
- `latestVisibleDetection` stays `null` until the visible motion detector finds a moving blob, even if `visibleSource.state` is already `live`.
- `result.json` can become `ok: true` with poor quality if the visible detections are noisy, the thermal centroid barely moves, or the visible/thermal fields of view do not overlap well.

## Timing Guidance

- Use thermal `monotonicTimestampNs` as the primary thermal timestamp source.
- Visible preview timestamps are estimated into monotonic time from preview `timestamp_ms`.
- Matching uses a bounded monotonic time window; default is `150 ms`.
- Transform estimates become more stable once the target has moved across a broader area in both image spaces.

## Safety Notes

- This service is additive and parallel.
- It does not modify the stereo sender.
- It does not alter the thermal MJPEG/raw endpoints.
- It is safe to leave running in `waiting_for_visible_source` until the existing preview publisher becomes active.
