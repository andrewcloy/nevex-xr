# P2 Pro Thermal XR Integration

This note describes the Jetson-local thermal delivery path for the InfiRay P2 Pro.

The thermal path is intentionally separate from the visible stereo sender.

- Visible stereo sender: `ws://<jetson-ip>:8090/jetson/messages`
- Thermal server: `http://<jetson-ip>:8092`

The thermal server currently binds to `127.0.0.1:8092` by default for bring-up.
Expose it more broadly only when the XR-side client is ready to consume it.

## Preferred XR Consumption

Use MJPEG first for the fastest Android/XR integration:

- `GET /stream.mjpeg?palette=grayscale`

Why this is the preferred first step:

- lowest integration complexity
- easy to validate in browsers and Android networking code
- no protocol coupling with the stereo sender
- each multipart frame carries timing and temperature headers

Recommended first XR mode:

- consume grayscale MJPEG for display
- poll `GET /meta.json` only when additional metadata snapshots are needed
- keep raw thermal consumption separate until a raw-data client path is needed

## Endpoints

Base URL:

- `http://<jetson-ip>:8092`

Health and metadata:

- `GET /healthz`
- `GET /meta.json`
- `GET /metrics.json`

Frame payloads:

- `GET /thermal_display/latest.png`
- `GET /thermal_display/latest.png?palette=inferno`
- `GET /thermal_raw/latest.bin`
- `GET /stream.mjpeg?palette=grayscale`
- `GET /stream.mjpeg?palette=inferno`

Legacy aliases retained for convenience:

- `GET /thermal/latest.png`
- `GET /thermal/raw16le.bin`

## Standardized Formats

### Thermal Display

`thermal_display` is the XR-facing image plane.

- dimensions: `256x192`
- format: `gray8`
- default palette: `grayscale`
- optional palette: `inferno`

The grayscale display is derived from the preserved thermal raw plane, not from a
separate fused visible-light transport.

### Thermal Raw

`thermal_raw` preserves the extracted thermal words.

- dimensions: `256x192`
- format: `uint16_le_kelvin_x64`
- bytes per frame: `98304`

Temperature conversion:

- `celsius = (raw_word / 64.0) - 273.15`

## Metadata

`GET /meta.json` returns:

- thermal display dimensions and format
- raw plane dimensions and format
- current endpoints
- the latest frame metadata

Key timing and temperature fields:

- `frameIndex`
- `timestampMs`
- `monotonicTimestampNs`
- `captureAgeMs`
- `captureIntervalMs`
- `captureFpsObserved`
- `minCelsius`
- `maxCelsius`
- `avgCelsius`
- `centerCelsius`

## MJPEG Frame Headers

Each `multipart/x-mixed-replace` frame currently includes:

- `X-Thermal-Frame-Index`
- `X-Thermal-Timestamp-Ms`
- `X-Thermal-Monotonic-Ns`
- `X-Thermal-Capture-Age-Ms`
- `X-Thermal-Capture-Fps-Observed`
- `X-Thermal-Palette`
- `X-Thermal-Min-Celsius`
- `X-Thermal-Max-Celsius`
- `X-Thermal-Avg-Celsius`
- `X-Thermal-Center-Celsius`
- `X-Thermal-Active-Clients`

These headers are intended for later fusion alignment and XR-side timing analysis.

## Expected Rate And Latency

Current observed Jetson-local behavior during bring-up:

- capture/update rate: approximately `25 fps`
- average MJPEG frame interval: approximately `40.0 ms`
- average local capture age during stream: approximately `12.1 ms`
- max local capture age in a 50-frame sample: approximately `34.2 ms`
- frame gaps observed in a 50-frame local sample: `0`

These numbers were measured on loopback and should be treated as bring-up
baselines, not final over-the-network XR latency guarantees.

## Resource Impact

Current observed CPU usage on the Jetson during one active MJPEG client:

- thermal server: approximately `5.06%`
- stereo sender: approximately `0.0%` over the same sample window

The thermal path should remain isolated and must not be merged into the stereo
sender during this phase.

## Integration Notes For XR

First-stage Android/XR integration should:

1. open `GET /stream.mjpeg?palette=grayscale`
2. decode JPEG frames at `256x192`
3. track `X-Thermal-Frame-Index` and `X-Thermal-Monotonic-Ns`
4. optionally poll `GET /meta.json` for a consistent metadata snapshot
5. keep the stereo WebSocket on `8090` unchanged

Deferred work for later fusion:

- visible/thermal timestamp alignment
- shared transport or envelope design
- FOV calibration and registration
- thermal/visible overlay policy
- network exposure and auth hardening for non-local clients
