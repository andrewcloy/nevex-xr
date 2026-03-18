# P2 Pro Thermal XR Integration

This note describes the Jetson-local thermal delivery path for the InfiRay P2 Pro.

The thermal path is intentionally separate from the visible stereo sender and must
remain separate during this phase.

- Visible stereo sender: `ws://<jetson-ip>:8090/jetson/messages`
- Thermal server: `http://<jetson-ip>:8092`

No thermal data is merged into the stereo sender protocol in this pass.

## Thermal Service Bring-Up

Preferred bring-up command:

- `./jetson_runtime/ensure_p2_pro_thermal_server.sh`

Explicit operator commands:

- `./jetson_runtime/ensure_p2_pro_thermal_server.sh start`
- `./jetson_runtime/ensure_p2_pro_thermal_server.sh stop`
- `./jetson_runtime/ensure_p2_pro_thermal_server.sh restart`
- `./jetson_runtime/ensure_p2_pro_thermal_server.sh status`

Force a clean thermal-only restart:

- `NEVEX_P2_PRO_THERMAL_FORCE_RESTART=1 ./jetson_runtime/ensure_p2_pro_thermal_server.sh`

Useful overrides:

- `NEVEX_P2_PRO_DEVICE_PATH=/dev/video2`
- `NEVEX_P2_PRO_THERMAL_HOST=0.0.0.0`
- `NEVEX_P2_PRO_THERMAL_PORT=8092`
- `NEVEX_P2_PRO_FPS=25`

The helper script only manages the separate Python thermal service on `:8092`.
It does not touch the stereo sender on `:8090`.

`status` behavior:

- prefers `GET /status.json` when the live thermal service supports it
- falls back to `GET /healthz` on older live builds so operators still get useful output
- reports only on the thermal service path and does not inspect or modify the stereo sender

## Preferred XR Consumption

Use MJPEG first for the fastest Android/XR integration:

- `GET /stream.mjpeg?palette=grayscale`

Why this is the preferred first step:

- lowest integration complexity
- easy to validate in browsers and Android networking code
- no protocol coupling with the stereo sender
- each multipart frame carries timing headers for later alignment work
- the server remains usable even if the thermal camera temporarily disconnects

Recommended first XR mode:

- consume grayscale MJPEG for display
- use MJPEG frame headers for per-frame timing
- poll `GET /meta.json` only when a fresh contract snapshot is needed
- keep raw thermal consumption separate until a raw-data client path is needed

## Exact Endpoints

Base URL:

- `http://<jetson-ip>:8092`

Health and metadata:

- `GET /healthz`
- `GET /status.json`
- `GET /meta.json`
- `GET /metrics.json`

Frame payloads:

- `GET /thermal_display/latest.png`
- `GET /thermal_display/latest.png?palette=inferno`
- `GET /thermal_raw/latest.bin`
- `GET /stream.mjpeg?palette=grayscale`
- `GET /stream.mjpeg?palette=inferno`

Legacy aliases retained for compatibility:

- `GET /thermal/latest.png`
- `GET /thermal/raw16le.bin`

Practical usage:

- `GET /healthz` reports service reachability plus an explicit thermal health state
- `GET /status.json` returns a small polling-friendly summary for operators, XR tooling, reconnect logic, and registration geometry
- `GET /meta.json` returns a stable contract snapshot for display, raw, source, geometry, endpoints, frame timing, and health
- `GET /metrics.json` returns a lighter-weight polling payload for ongoing status checks
- `GET /thermal_display/latest.png` returns the newest normalized thermal display frame
- `GET /thermal_raw/latest.bin` returns the newest raw 16-bit thermal plane plus lightweight metadata headers
- `GET /stream.mjpeg?...` is the preferred XR display path

Compact calibration-support summary:

- `status.json.registration` and `meta.json.registration` now group the most important registration assumptions into one block
- this block is intended to save the XR app or operator tools from having to join timing, source, and geometry data manually for each session

## Thermal Health States

`GET /healthz` and the JSON metadata endpoints expose a `health.state` field with
one of these values:

- `connected`: the device node exists and the service is up, but a fresh frame has not been published yet
- `streaming`: fresh frames are arriving and capture age is inside the stale threshold
- `stale`: the service still has a last frame, but it is older than the configured stale threshold
- `error`: the device is missing or capture/open/read is currently failing

Related health fields include:

- `devicePresent`
- `captureOpen`
- `captureAgeMs`
- `staleAfterMs`
- `captureErrorCount`
- `consecutiveErrorCount`
- `reconnectAttemptCount`
- `lastErrorText`
- `lastFrameAtMs`
- `lastErrorAtMs`
- `serviceUptimeMs`

## Standardized Formats

### Thermal Display

`thermal_display` is the XR-facing image plane.

- dimensions: `256x192`
- source format: `gray8`
- default palette: `grayscale`
- optional palette: `inferno`

Notes:

- `palette=grayscale` preserves the normalized 8-bit thermal image directly
- `palette=grayscale` is the recommended view for manual by-eye alignment and normal operator/runtime viewing
- `palette=inferno` returns a colorized output frame for debugging, contrast exploration, and operator false-color inspection
- grayscale is the recommended XR ingest default because it keeps interpretation simple and leaves false-color policy to the client

### Thermal Raw

`thermal_raw` preserves the extracted thermal words.

- dimensions: `256x192`
- format: `uint16_le_kelvin_x64`
- bytes per pixel: `2`
- bytes per frame: `98304`
- endianness: `little`

Temperature conversion:

- `celsius = (raw_word / 64.0) - 273.15`

The raw path is intentionally separate from the display path.

Raw/display interpretation guidance:

- use the display plane for live viewing and manual registration
- use grayscale display first for alignment judgments, then use inferno only if it helps inspect ambiguous heat boundaries
- use the raw path for future fusion, temperature analysis, or any later registration logic that needs stable numeric thermal values rather than display normalization

## Geometry And Orientation Assumptions

The thermal service now exposes geometry and source metadata under:

- `meta.json.geometry`
- `meta.json.source`
- `status.json.geometry`
- `status.json.source`

Current stable assumptions:

- capture geometry is `256x384`
- display geometry is `256x192`
- raw geometry is `256x192`
- `frameLayout=split_display_plus_raw` means the server is treating the capture as a height split
- for split frames, the top half is treated as the display plane and the bottom half is treated as the raw thermal plane
- the server applies no mirror, flip, or rotation correction
- the thermal output should therefore be treated as capture-native and still uncalibrated relative to visible-light optical orientation

Orientation guidance:

- `rotationDegreesClockwise=0`
- `mirroredHorizontally=false`
- `flippedVertically=false`
- `opticalOrientationCalibrated=false`

These fields mean only that the Jetson server is not transforming the thermal image.
They do not claim that the current output is already registered to the visible cameras.

Palette/source guidance:

- `selectedPalette` is request-scoped, not a global service state
- `sourceMode=uvc_split_display_plus_raw` is the expected P2 Pro mode during current registration experiments
- if the source mode changes away from split capture, re-check registration assumptions before using saved transforms

## Metadata Contract

`GET /meta.json` returns:

- endpoint paths
- source identity and mode
- geometry and orientation assumptions
- compact registration assumptions
- thermal display contract
- raw contract
- current health snapshot
- a stable frame timing block
- service session identity for restart detection
- the full parsed thermal metadata object for debugging

Key per-frame fields for future fusion and XR timing work:

- `frame.frameIndex`
- `frame.timestampMs`
- `frame.monotonicTimestampNs`
- `frame.captureAgeMs`
- `frame.captureIntervalMs`
- `frame.captureFpsObserved`
- `frame.minCelsius`
- `frame.maxCelsius`
- `frame.avgCelsius`
- `frame.centerCelsius`

The same timing fields are also retained under `metadata` for compatibility with
the earlier contract.

`GET /status.json` is the smallest summary payload and includes:

- `healthState`
- `serviceSessionId`
- `registration.primaryTimingField`
- `registration.restartBoundaryField`
- `registration.frameIndexScope`
- `registration.sourceMode`
- `registration.frameLayout`
- `registration.displayPlaneRegion`
- `registration.rawPlaneRegion`
- `registration.orientationReference`
- `registration.serverTransformApplied`
- `source.sourceMode`
- `source.selectedPalette`
- `geometry.captureWidth`
- `geometry.captureHeight`
- `geometry.displayWidth`
- `geometry.displayHeight`
- `geometry.rawWidth`
- `geometry.rawHeight`
- `geometry.frameLayout`
- `geometry.orientation`
- `frame.frameIndex`
- `frame.timestampMs`
- `frame.monotonicTimestampNs`
- `frame.captureAgeMs`
- `frame.captureIntervalMs`
- `frame.captureFpsObserved`
- `frame.displayWidth`
- `frame.displayHeight`

`GET /metrics.json` is the lighter polling payload and includes:

- `serviceSessionId`
- `healthState`
- `frameIndex`
- `timestampMs`
- `monotonicTimestampNs`
- `captureAgeMs`
- `captureIntervalMs`
- `captureFpsObserved`
- `displayWidth`
- `displayHeight`
- `rawWidth`
- `rawHeight`
- `selectedPalette`
- `health`

## MJPEG Frame Headers

Each `multipart/x-mixed-replace` frame currently includes:

- `X-Thermal-Service-Session-Id`
- `X-Thermal-Frame-Index`
- `X-Thermal-Timestamp-Ms`
- `X-Thermal-Monotonic-Ns`
- `X-Thermal-Capture-Age-Ms`
- `X-Thermal-Capture-Interval-Ms`
- `X-Thermal-Capture-Fps-Observed`
- `X-Thermal-Palette`
- `X-Thermal-Health-State`
- `X-Thermal-Min-Celsius`
- `X-Thermal-Max-Celsius`
- `X-Thermal-Avg-Celsius`
- `X-Thermal-Center-Celsius`
- `X-Thermal-Active-Clients`
- `X-Thermal-Frame-Width`
- `X-Thermal-Frame-Height`

These headers are intended for later fusion alignment and XR-side timing analysis.

## Raw16 Binary Headers

`GET /thermal_raw/latest.bin` also includes lightweight headers so the raw path is
self-describing without requiring a second request:

- `X-Thermal-Service-Session-Id`
- `X-Thermal-Frame-Index`
- `X-Thermal-Timestamp-Ms`
- `X-Thermal-Monotonic-Ns`
- `X-Thermal-Capture-Age-Ms`
- `X-Thermal-Capture-Interval-Ms`
- `X-Thermal-Capture-Fps-Observed`
- `X-Thermal-Health-State`
- `X-Thermal-Raw-Width`
- `X-Thermal-Raw-Height`
- `X-Thermal-Raw-Format`
- `X-Thermal-Raw-Endianness`
- `X-Thermal-Min-Celsius`
- `X-Thermal-Max-Celsius`
- `X-Thermal-Avg-Celsius`
- `X-Thermal-Center-Celsius`

The raw payload body is exactly `width * height * 2` bytes of contiguous
little-endian `uint16` words.

## Recommended Polling Cadence

For the XR client:

- keep `GET /stream.mjpeg?palette=grayscale` open continuously for display
- optionally poll `GET /status.json` at approximately `1 Hz` if the client wants a very small reconnect/status summary
- poll `GET /metrics.json` at approximately `1 Hz` to `2 Hz`
- poll `GET /meta.json` only on initial connect, palette change, reconnect, or troubleshooting
- avoid polling `thermal_display/latest.png` in parallel with MJPEG unless a snapshot file is explicitly needed

For an ops/debug client:

- `GET /status.json` can be polled at `1 Hz`
- `GET /healthz` can be polled at `1 Hz`
- `GET /metrics.json` can be polled at `1 Hz`

## Reconnect Expectations

The thermal service is designed to stay up while retrying camera access.

Expected behavior:

- if the P2 Pro is unplugged, the service remains reachable on `:8092`
- health transitions to `error` or `stale`
- `captureErrorCount` and `reconnectAttemptCount` increase while retries continue
- after the device is replugged and V4L2 recovers, the service should resume publishing frames without restarting the Python server

XR-side guidance:

- if MJPEG stops delivering frames, consult `GET /healthz` or `GET /metrics.json`
- if available, `GET /status.json` is the fastest small-payload polling path for reconnect logic
- if health is `error` or `stale`, keep the UI in a reconnecting state and reopen the MJPEG request after a short backoff
- treat `frameIndex` as a fresh sequence after a thermal server restart; do not assume continuity across process restarts
- detect a thermal service restart by a change in `serviceSessionId`

## Future Synchronization Notes

This pass does not implement thermal/visible fusion.

It does prepare the thermal side for later timing alignment by keeping these fields
stable and easy to consume:

- `serviceSessionId`
- `frameIndex`
- `timestampMs`
- `monotonicTimestampNs`
- `captureAgeMs`
- `captureIntervalMs`
- `captureFpsObserved`

When future thermal/visible synchronization work begins, the XR app should prefer:

- `monotonicTimestampNs` for same-device alignment math
- `serviceSessionId` to detect thermal service restarts and frame index epoch changes
- `frameIndex` for continuity and gap detection
- `captureAgeMs` for deciding whether a frame is still useful at presentation time

Recommended source of truth for registration and future fusion:

- use `monotonicTimestampNs` as the primary timing anchor
- use `serviceSessionId + frameIndex` as the continuity key within the thermal service
- treat `timestampMs` as a wall-clock debugging field, not the primary alignment clock
- treat `captureAgeMs` as a response-time freshness metric that depends on when the endpoint was queried
- treat `frameIndex` as monotonic only inside a single `serviceSessionId`

Practical timing rule:

- for XR-side manual registration experiments, trust `monotonicTimestampNs` first, use `serviceSessionId` to detect restarts, and use `captureAgeMs` only as a freshness check when deciding whether a frame is recent enough to align against

Still deferred for the later fusion phase:

- visible/thermal timestamp alignment strategy
- shared transport or envelope design
- FOV calibration and registration
- thermal/visible overlay policy
- network exposure and auth hardening for non-local clients

## Expected Rate And Latency

Current observed Jetson-local behavior during bring-up:

- capture/update rate: approximately `25 fps`
- average MJPEG frame interval: approximately `40.0 ms`
- average local capture age during stream: approximately `12.1 ms`
- max local capture age in a 50-frame sample: approximately `34.2 ms`
- frame gaps observed in a 50-frame local sample: `0`

These numbers were measured on loopback and should be treated as bring-up
baselines, not final over-the-network XR latency guarantees.

## Registration Workflow

Recommended first manual alignment loop:

1. ensure the thermal service is healthy with `./jetson_runtime/ensure_p2_pro_thermal_server.sh status`
2. confirm `GET /status.json` reports `healthState=streaming`
3. optionally inspect `GET /meta.json` to confirm `sourceMode`, `frameLayout`, split-plane assumptions, and `serviceSessionId`
4. launch the XR app in Live thermal mode
5. use XR-side alignment controls to adjust translation, rotation, scale, or any other registration parameters
6. align thermal by eye using grayscale display first; use inferno only as a debug aid if feature boundaries are hard to see
7. record the final transform values, or trust the XR app's persisted calibration values if that workflow is already in use
8. restart the thermal service or XR app and verify the persisted transform still produces the expected alignment

Operator note:

- if the thermal image looks mirrored, flipped, or rotated in XR, treat that as a registration/calibration finding and record the XR-side correction first
- use `status.json.registration` as the fastest single block for restart boundary, timing anchor, plane interpretation, and orientation assumptions during a calibration session
- do not change the Jetson thermal service orientation behavior during the first manual registration pass unless a deliberate server-side transform policy is chosen later

## Resource Impact

Current observed CPU usage on the Jetson during one active MJPEG client:

- thermal server: approximately `5.06%`
- stereo sender: approximately `0.0%` over the same sample window

The thermal path should remain isolated and must not be merged into the stereo
sender during this phase.
