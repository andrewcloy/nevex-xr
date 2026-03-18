# Thermal-Visible Calibration Service

This service adds a separate thermal-to-visible calibration path for moving hot targets without changing the stereo sender protocol on `:8090` or the thermal stream format on `:8092`.

## Runtime Model

- Thermal detections come from the existing thermal service raw endpoint at `http://127.0.0.1:8092/thermal_raw/latest.bin`.
- Visible detections come from the existing Jetson preview publisher shared-memory output when that publisher is already active.
- The calibration service does not start a second visible capture path by default.
- If no preview publisher is active, the calibration service remains healthy and reports `waiting_for_visible_source`.
- In the current sender runtime, the preview publisher is only started after a client connects to `ws://<jetson>:8090/jetson/messages`.
- When that client disconnects and the sender tears down the provider, the preview publisher exits and the calibration service returns to `waiting_for_visible_source`.

## Detection And Gating

- Thermal detection now prefers a moving hot region, not just the absolute hottest static pixel.
- Visible detection now favors compact, continuity-friendly motion blobs instead of generic broad scene motion.
- Matched thermal/visible samples are only accepted when they pass quality gates:
  - tight enough time alignment
  - distinct enough thermal blob
  - strong enough visible motion
  - enough step-to-step motion in both thermal and visible spaces
  - no broad or diffuse motion blobs
- The solver only runs after there are enough accepted samples and enough spread in both spaces.
- Solves are flagged or rejected if scale is negative, scale magnitude is absurd, offsets are implausible, or residual error is too high.

## Endpoints

- `/healthz`
  - Lightweight summary.
  - Reports the current calibration state and whether a ready result is published.
- `/status.json`
  - Full live status.
  - Includes current calibration state, source state, latest detections, accepted/rejected sample counts, rejection reasons, sample spread, `overlapReadiness`, the latest solve attempt, and `orientationDiagnostic`.
- `/result.json`
  - Compact result surface for XR/tooling polling.
  - Publishes `offsetX`, `offsetY`, `scale`, `confidence`, and `residualRmsePx` only when the current solve is publishable.
  - Also includes `resultState`, `resultNote`, `solveValid`, `candidateTransform`, `overlapReadinessSummary`, and `orientationDiagnosticSummary`.
  - `overlapReadinessSummary` is the easiest compact surface for setup work: it includes `state`, `physicallyViable`, `blockingFactors`, and `recommendedAction`.
- `/meta.json`
  - Static-ish metadata about sources, detection methods, and quality gates.

## Calibration States

`status.json` and `healthz` now report the current state using these values:

- `waiting_for_visible_source`
  - No preview publisher is active yet.
- `waiting_for_motion`
  - The visible source is live, but there is not yet a distinct shared moving hot target.
- `collecting_samples`
  - Some quality-matched samples exist, but there are not enough accepted samples or enough spread yet.
- `solving`
  - The service is evaluating an accepted sample set.
- `result_ready`
  - A publishable coarse transform is available.
- `low_confidence`
  - A solve was attempted, but it is not trustworthy enough to treat as a ready coarse initializer.
- `failed`
  - A source/runtime error occurred.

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
5. Wait for `status.json` to move from `waiting_for_visible_source` to `waiting_for_motion`.
6. Start polling `status.json` or `result.json` once per second so you can watch `overlapReadiness` / `overlapReadinessSummary` first, then `orientationDiagnostic` / `orientationDiagnosticSummary` if overlap looks plausible.
7. Wave a warm hand or fingertip through the overlapping thermal and visible field of view.
   Use a broad, smooth sweep for about 30 to 60 seconds.
   Try to cross the center and edges of the overlap instead of hovering in one spot.
8. While waving, watch:
   - `overlapReadiness.state`
   - `overlapReadiness.physicallyViable`
   - `overlapReadiness.blockingFactors`
   - `overlapReadiness.recommendedAction`
   - `overlapReadiness.score`
   - `overlapReadiness.timeAlignedPairCount`
   - `overlapReadiness.sharedCentralPairCount`
   - `overlapReadiness.checks.visibleMotionEdgeBiased`
   - `overlapReadiness.checks.hasTimeAlignedPairs`
   - `overlapReadiness.checks.hasSharedCentralPairs`
   - `overlapReadiness.latestThermalInsidePreferredCentralRegion`
   - `overlapReadiness.latestVisibleInsidePreferredCentralRegion`
   - `overlapReadiness.latestThermalNearEdge`
   - `overlapReadiness.latestVisibleNearEdge`
   - `orientationDiagnostic.bestHypothesisId`
   - `orientationDiagnostic.bestVisibleEye`
   - `orientationDiagnostic.dominant`
   - `orientationDiagnostic.likelyIssue`
   - the per-hypothesis `score`, `solveValid`, `positiveScale`, and `residualRmsePx`
9. Watch `status.json` move through:
   - `waiting_for_motion`
   - `collecting_samples`
   - `result_ready` or `low_confidence`
10. Poll `result.json` for the current coarse transform.

If the visible source drops away, `visibleSource.state` returns to `waiting_for_preview_publisher`. A previously published coarse result may still remain in `result.json` until a new solve session replaces it.

## Better Calibration Motion

Low-confidence solves usually happen because the solver is not seeing the same moving target in both spaces. Common causes:

- the thermal hotspot barely moves, so thermal spread is too small
- the visible motion detector is following unrelated scene motion
- the target only moves in a tiny region of the overlap
- loose mounting or mismatched FOV makes apparent motion inconsistent

To get a better coarse solve:

- use a warm fingertip or warm hand, not a generic room object
- move it through a clearly overlapping region visible in both thermal and visible views
- span a meaningful part of the image, not just a few pixels of drift
- avoid huge whole-scene motion or camera shake
- keep motion smooth enough that the same target can be tracked across consecutive frames

Current built-in guidance values:

- minimum accepted sample count: `6`
- minimum thermal spread: `6 px`
- minimum visible spread: `45 px`
- accepted match time window: `90 ms`

In practice, more movement is better. A small wobble can still leave the service in `collecting_samples` or `low_confidence`.

## Physical Overlap Sanity Pass

Run this before chasing solver tuning or eye/orientation theories:

1. Stabilize the thermal sensor and visible cameras as much as practical.
2. Activate the normal preview path through `ws://<jetson>:8090/jetson/messages`.
3. Use a very obvious warm target such as a fingertip or warm hand.
4. Move slowly and broadly through the most central shared region you believe both sensors can see.
5. Keep the rest of the scene steady so the visible tracker is not distracted by global motion.
6. Watch `overlapReadiness` instead of expecting an immediate solve.
7. Do not expect a solve until `overlapReadiness.state` reaches `overlapLikely` and `overlapReadiness.physicallyViable` is `true`.

What `overlapReadiness` is trying to answer:

- are both sensors seeing recent confident targets at all
- are thermal and visible detections landing in roughly the same time window
- is the target moving enough in each image to support calibration
- are detections staying near the center instead of hugging the edges
- is there enough shared central-region motion to make solving physically plausible

Key fields:

- `overlapReadiness.state`
  - `overlapUnknown`: there is not enough recent thermal/visible evidence yet to judge overlap
  - `overlapWeak`: both sensors may be seeing something, but shared usable motion still looks too weak, too edge-biased, or too poorly aligned in time
  - `overlapLikely`: recent time-aligned central motion looks strong enough that calibration attempts are physically plausible
- `overlapReadiness.physicallyViable`
  - compact yes/no answer for whether calibration attempts are worth expecting yet
- `overlapReadiness.blockingFactors`
  - compact list of what is still missing, such as `thermal_motion_too_small`, `visible_target_edge_biased`, `no_time_aligned_pairs`, or `no_shared_central_motion`
- `overlapReadiness.recommendedAction`
  - one short operator-facing next step based on the strongest current blocker
- `overlapReadiness.timeAlignedPairCount`
  - recent thermal/visible detections that line up in time without needing to be accepted solve samples
- `overlapReadiness.sharedCentralPairCount`
  - recent time-aligned detections where both sensors saw the target inside the preferred central region
- `overlapReadiness.thermalMovingEnough`
  - whether the recent thermal target span is large enough to be useful
- `overlapReadiness.visibleMovingEnough`
  - whether the recent visible target span is large enough to be useful
- `overlapReadiness.checks.visibleMotionEdgeBiased`
  - whether visible motion is clustering near the image edges instead of the middle
- `overlapReadiness.checks.hasTimeAlignedPairs`
  - whether any recent thermal and visible detections line up in time at all
- `overlapReadiness.checks.hasSharedCentralPairs`
  - whether any recent time-aligned detections are shared in the preferred central region at all
- `overlapReadiness.sharedCentralMotionReady`
  - whether recent time-aligned central motion looks good enough to justify expecting calibration to work
- `overlapReadiness.latestThermalInsidePreferredCentralRegion`
  - whether the latest thermal target is in the preferred central region
- `overlapReadiness.latestVisibleInsidePreferredCentralRegion`
  - whether the latest visible target is in the preferred central region
- `overlapReadiness.latestThermalNearEdge`
  - whether the latest thermal target is too close to an image edge
- `overlapReadiness.latestVisibleNearEdge`
  - whether the latest visible target is too close to an image edge

Practical interpretation:

- if `overlapReadiness.state` stays `overlapUnknown`, the service is still not seeing both sides of the motion clearly enough to judge overlap
- if `overlapReadiness.physicallyViable` stays `false`, do not expect a solve yet even if some detections are present
- if `overlapReadiness.blockingFactors` includes `visible_target_edge_biased`, physical overlap is probably poor because visible motion is hugging the edges instead of the middle
- if `overlapReadiness.blockingFactors` includes `thermal_motion_too_small`, the warm target motion is not usable yet even if the thermal detector sees it
- if `overlapReadiness.blockingFactors` includes `no_time_aligned_pairs`, both sensors may be seeing activity but not the same target in the same time window
- if `overlapReadiness.blockingFactors` includes `no_shared_central_motion`, there is still no recent shared central motion at all
- if `overlapReadiness.state` stays `overlapWeak` with `insufficient_time_aligned_pairs`, both sensors may be active but they are not seeing the same target in the same time window often enough
- if `overlapReadiness.state` stays `overlapWeak` with `shared_motion_outside_central_region`, the target is probably living near edges instead of the shared center
- if `overlapReadiness.state` stays `overlapWeak` with `thermal_target_edge_biased` or `visible_target_edge_biased`, move the warm target back through the middle before expecting calibration
- if `overlapReadiness.state` reaches `overlapLikely` but solves still stay poor, then it becomes worth revisiting solve quality or orientation hypotheses

If you cannot get `overlapReadiness.sharedCentralMotionReady` to turn true during a deliberate pass, calibration should usually be deferred until the hardware mounting or placement improves.
If you cannot get `overlapReadiness.physicallyViable` to turn true, calibration should still be considered physically deferred.

## Orientation Diagnostic

The orientation diagnostic is observational only:

- it does not flip feeds automatically
- it does not change the active solve path
- it does not weaken current gating

It scores recent motion under these simple hypotheses:

- `as_is`
- `flip_x`
- `flip_y`
- `rotate_180`

When both visible-eye histories are available, it also compares the configured eye and the opposite eye assumption.

Use it like this during a live pass after `overlapReadiness` starts looking plausible:

- activate the preview path through the normal `ws://<jetson>:8090/jetson/messages` client path
- wait for `waiting_for_motion`
- wave a warm fingertip or hand through the overlap for 30 to 60 seconds
- keep the scene otherwise steady
- compare the hypothesis scores instead of forcing a transform

Signs that orientation mismatch is the stronger problem:

- one non-`as_is` hypothesis repeatedly has the highest `score`
- `dominant: true` and `likelyIssue: "orientation_flip_candidate"`
- the best hypothesis has `solveValid: true` or a clearly lower `residualRmsePx` than the others

Signs that wrong-eye pairing may be the stronger problem:

- `bestVisibleEye` repeatedly favors the non-configured eye
- `dominant: true` and `likelyIssue: "visible_eye_pairing_candidate"`

Signs that physical overlap / mounting / timing is still the stronger problem:

- every hypothesis has very low `score`
- `dominant: false`
- `likelyIssue` stays near insufficient pairs, insufficient motion, or spread-too-small reasons
- the best hypothesis still has a poor residual or invalid solve

### Right-Eye Overlap Bias Test

If earlier passes weakly hint that the thermal overlap may line up better with the right-eye view, run a deliberate bias test before changing any configuration:

- activate the normal preview path through `ws://<jetson>:8090/jetson/messages`
- keep the scene otherwise steady
- move a warm fingertip or hand slowly and broadly through the overlap region you believe should belong to the right-eye view
- try to span the suspected shared area instead of making small local motions

What would justify trying a manual right-eye assumption next:

- `bestVisibleEye` favors `right` through most usable samples, not just a brief burst
- the right-eye hypotheses carry a real non-zero `score` advantage over left-eye hypotheses
- `dominant: true` appears repeatedly with `bestVisibleEye: "right"`
- right-eye hypotheses produce lower residuals or more `solveValid: true` windows than left-eye hypotheses

What does not justify changing the eye assumption yet:

- `bestVisibleEye` only flickers to `right` briefly
- `dominant` stays false
- usable windows collapse to `insufficient_pairs` or `insufficient_recent_motion`
- left and right hypotheses stay tied near zero score

## Interpreting Result Quality

Important fields:

- `matchedSampleCount`
  - accepted samples used by the current solve path
- `rejectedSampleCount`
  - candidate matches rejected by quality gating
- `overlapReadinessState`
  - compact overlap readiness summary: `overlapUnknown`, `overlapWeak`, or `overlapLikely`
- `overlapReadiness.physicallyViable`
  - compact answer to whether calibration is physically viable yet
- `overlapReadiness.blockingFactors`
  - the clearest compact list of what is still missing during physical setup work
- `overlapReadiness.recommendedAction`
  - the most useful next physical setup action to try
- `overlapReadiness.timeAlignedPairCount`
  - whether both sensors are seeing detections in the same recent time window
- `overlapReadiness.sharedCentralPairCount`
  - whether the shared motion is actually happening in the preferred central region
- `overlapReadiness.checks.visibleMotionEdgeBiased`
  - whether visible detections are staying near the edges, which usually means physical overlap is poor
- `overlapReadiness.sharedCentralMotionReady`
  - whether the physical overlap currently looks good enough to justify calibration attempts
- `sampleQuality.thermalSpreadPx`
  - how much the accepted thermal centroid set spans
- `sampleQuality.visibleSpreadPx`
  - how much the accepted visible centroid set spans
- `confidence`
  - heuristic signal only, not a precision guarantee
- `residualRmsePx`
  - lower is better; high values usually mean mismatched target motion or bad geometry
- `solveValid`
  - whether the current solve passed hard sanity checks
- `resultState`
  - whether the service thinks the current result is ready, low-confidence, or still waiting
- `orientationDiagnostic.bestHypothesisId`
  - which orientation assumption currently scores highest
- `orientationDiagnostic.bestVisibleEye`
  - whether recent motion fits the configured eye or the opposite-eye assumption better
- `orientationDiagnostic.dominant`
  - whether one hypothesis is meaningfully ahead of the next-best score
- `orientationDiagnostic.likelyIssue`
  - a compact hint about whether the current limit looks like orientation, eye pairing, or just weak shared motion
- `orientationDiagnostic.hypotheses[*].score`
  - observational score only; higher is better
- `orientationDiagnostic.hypotheses[*].positiveScale`
  - whether that hypothesis yields a positive scale
- `orientationDiagnostic.hypotheses[*].solveValid`
  - whether that hypothesis passes sanity checks without being applied

Interpretation:

- `result_ready` with positive scale and moderate residual can be used as a coarse initializer.
- `low_confidence` means treat the result as suspect; do not trust it as a final alignment.
- `ok: false` in `result.json` means no publishable transform is currently available.
- `overlapWeak` or `overlapUnknown` usually means fix physical overlap, mounting, or motion placement before chasing solver details.
- `overlapReadiness.physicallyViable: false` means calibration should still be treated as a setup problem, not a solve-quality problem.
- `dominant: true` with a non-`as_is` best hypothesis is a strong hint that the current physical orientation assumption is wrong.
- `dominant: true` with the opposite `bestVisibleEye` is a strong hint that the wrong visible-eye pairing assumption is being used.
- low scores across every hypothesis usually mean the backend is still correctly refusing weak data, and the hardware overlap/motion/timing problem should be fixed first.

Auto-calibration is currently a coarse initializer, not a final precision solve. XR-side manual adjustment or later refinement is still expected.

## Runtime Notes

- The current sender path launches the preview publisher as a child similar to:

```bash
python3 jetson_runtime/app.py --mode stereo-preview-publisher --json --preview-publish-fps 60 --preview-shm-path /dev/shm/nevex_preview_<sender>_<session>.bin --preview-shm-slot-count 3 --preview-shm-slot-size-bytes 8388608 --profile headset_preview_720p60
```

- The calibration service discovers that process dynamically and reads the shared-memory ring buffer directly.
- `latestVisibleDetection` can be present while the service is still in `waiting_for_motion` if the visible path sees motion but the calibration loop does not yet have a distinct shared thermal/visible target.
- Poor quality incidental motion should now leave the service in `waiting_for_motion` or `collecting_samples` more often instead of publishing a junk solve.

## Timing Guidance

- Use thermal `monotonicTimestampNs` as the primary thermal timestamp source.
- Visible preview timestamps are estimated into monotonic time from preview `timestamp_ms`.
- Matching uses a broad discovery window of `150 ms`, but accepted samples are gated more tightly.
- Transform estimates become more stable once the target has moved across a broader area in both image spaces.

## Safety Notes

- This service is additive and parallel.
- It does not modify the stereo sender.
- It does not alter the thermal MJPEG/raw endpoints.
- It is safe to leave running in `waiting_for_visible_source` until the existing preview publisher becomes active.
