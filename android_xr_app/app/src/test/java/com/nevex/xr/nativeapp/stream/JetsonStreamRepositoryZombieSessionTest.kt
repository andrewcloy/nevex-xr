package com.nevex.xr.nativeapp.stream

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue
import org.json.JSONObject

class JetsonStreamRepositoryZombieSessionTest {
    @Test
    fun `grants healthy startup grace only after transport and source are running`() {
        assertTrue(
            shouldGrantHealthyStartupFirstFrameGrace(
                transportState = "running",
                sourceState = "running",
            ),
        )
        assertTrue(
            !shouldGrantHealthyStartupFirstFrameGrace(
                transportState = "running",
                sourceState = "waiting_for_visible_source",
            ),
        )
        assertTrue(
            !shouldGrantHealthyStartupFirstFrameGrace(
                transportState = "running",
                sourceState = null,
            ),
        )
    }

    @Test
    fun `ignores control-plane-only capabilities note until stronger evidence arrives`() {
        val signal = detectZombieSessionSignal(
            messageType = "capabilities",
            stereoFormatNote = "Jetson runtime control-plane bridge active. Continuous stereo_frame transport is intentionally disabled in this mode.",
        )

        assertNull(signal)
    }

    @Test
    fun `ignores waiting-for-visible-source warmup`() {
        val signal = detectZombieSessionSignal(
            messageType = "source_status",
            sourceState = "waiting_for_visible_source",
            sourceStatusText = "Visible preview is not active yet.",
        )

        assertNull(signal)
    }

    @Test
    fun `detects explicit preview denied before first frame`() {
        val signal = detectZombieSessionSignal(
            messageType = "source_status",
            sourceStatusText = "Visible preview denied by active owner.",
        )

        assertNotNull(signal)
        assertEquals("Preview unavailable", signal.sourceHealthText)
        assertTrue(signal.reason.contains("denied", ignoreCase = true))
    }

    @Test
    fun `ignores monocular fallback even if preview wording looks degraded`() {
        val signal = detectZombieSessionSignal(
            messageType = "source_status",
            sourceStatusText = "Visible preview denied by CAM0, but monocular fallback active and mirrored to stereo outputs.",
            previewStereoHealthy = false,
            monocularFallbackActive = true,
            captureHealthState = "healthy",
        )

        assertNull(signal)
    }

    @Test
    fun `recognizes preview monocular telemetry keys and avoids zombie classification`() {
        val signal = detectZombieSessionSignal(
            messageType = "source_status",
            payload = JSONObject().apply {
                put("sourceState", "running")
                put("statusText", "Preview stereo degraded but live frames remain available.")
                put(
                    "cameraTelemetry",
                    JSONObject().apply {
                        put("captureHealthState", "healthy")
                        put("previewStereoHealthy", false)
                        put("previewSingleCameraFallbackActive", true)
                        put("previewSourceEye", "left")
                        put("previewMissingEye", "right")
                        put("previewDuplicateSourceEye", "left")
                        put("previewMonocularModeHint", "single_camera_fallback")
                        put("previewMonocularDisplayModeHint", "mirror")
                    },
                )
            },
        )

        assertNull(signal)
    }

    @Test
    fun `detects terminal failure before first frame`() {
        val signal = detectZombieSessionSignal(
            messageType = "source_status",
            sourceStatusText = "Jetson preview publisher failed: Preview appsink pipeline reached EOS unexpectedly.",
            captureHealthState = "terminal_failure",
        )

        assertNotNull(signal)
        assertEquals("Preview failed", signal.sourceHealthText)
        assertTrue(signal.reason.contains("Preview publisher failed", ignoreCase = true))
    }

    @Test
    fun `detects explicit control-plane-only error payload`() {
        val signal = detectZombieSessionSignal(
            messageType = "error",
            errorMessage = "The sender is running in control-plane-only mode without live stereo frames.",
        )

        assertNotNull(signal)
        assertEquals("Control-plane only", signal.sourceHealthText)
        assertTrue(signal.reason.contains("control-plane", ignoreCase = true))
    }

    @Test
    fun `ignores healthy running source status`() {
        val signal = detectZombieSessionSignal(
            messageType = "source_status",
            sourceState = "running",
            sourceStatusText = "Live stereo imagery flowing.",
            captureHealthState = "healthy",
        )

        assertNull(signal)
    }

    @Test
    fun `degraded monocular live sessions are not marked fully healthy`() {
        val snapshot = JetsonStreamSnapshot(
            connected = true,
            hasLiveFrame = true,
            lastError = null,
            previewStereoHealthy = false,
            monocularFallbackActive = true,
        )

        assertTrue(!snapshot.isHealthy)
    }
}
