package com.nevex.xr.nativeapp.ui.overlay

import android.graphics.Bitmap
import android.graphics.Color as AndroidColor
import android.os.SystemClock
import android.util.Log
import androidx.compose.foundation.Image
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import kotlin.math.abs
import kotlin.math.roundToInt

private const val EDGE_MODE_LOG_TAG = "NevexXrUi"
private const val EDGE_MODE_MAX_SOURCE_WIDTH = 256
private const val EDGE_MODE_PROCESS_INTERVAL_MS = 48L
private const val EDGE_MODE_IDLE_POLL_INTERVAL_MS = 12L
private const val EDGE_MODE_LOG_INTERVAL_FRAMES = 45L
private const val EDGE_MODE_BACKGROUND_RED = 4
private const val EDGE_MODE_BACKGROUND_GREEN = 3
private const val EDGE_MODE_BACKGROUND_BLUE = 1
private const val EDGE_MODE_AMBER_RED = 255
private const val EDGE_MODE_AMBER_GREEN = 208
private const val EDGE_MODE_AMBER_BLUE = 84
private const val EDGE_MODE_RESPONSE_GAIN = 1.15f

@Composable
fun VisibleEdgeDetectOverlay(
    sourceBitmap: Bitmap?,
    frameId: Long?,
    threshold: Float,
    modifier: Modifier = Modifier,
) {
    // EDGE MODE: backend-rendered on Jetson for live responsiveness.
    // local XR edge renderer disabled for normal live path.
    // This composable remains only as a dormant fallback/debug hook.
    val edgeMask = rememberVisibleEdgeMask(
        sourceBitmap = sourceBitmap,
        frameId = frameId,
        threshold = threshold,
    )
    if (edgeMask != null) {
        Image(
            bitmap = edgeMask,
            contentDescription = "Stylized visible edge detect surface",
            contentScale = ContentScale.Crop,
            modifier = modifier,
        )
    }
}

@Composable
private fun rememberVisibleEdgeMask(
    sourceBitmap: Bitmap?,
    frameId: Long?,
    threshold: Float,
): ImageBitmap? {
    var edgeMask by remember { mutableStateOf<ImageBitmap?>(null) }
    var lastLoggedFrameId by remember { mutableLongStateOf(Long.MIN_VALUE) }
    var requestSequence by remember { mutableLongStateOf(0L) }
    var processedSequence by remember { mutableLongStateOf(0L) }
    val latestBitmap by rememberUpdatedState(sourceBitmap)
    val latestFrameId by rememberUpdatedState(frameId)
    val latestThreshold by rememberUpdatedState(threshold)
    val latestBitmapIdentity by rememberUpdatedState(sourceBitmap?.let(System::identityHashCode) ?: -1)

    LaunchedEffect(frameId, latestBitmapIdentity, threshold) {
        if (sourceBitmap == null || sourceBitmap.isRecycled || frameId == null) {
            edgeMask = null
            requestSequence = 0L
            processedSequence = 0L
            return@LaunchedEffect
        }
        requestSequence += 1L
        val shouldLog = lastLoggedFrameId == Long.MIN_VALUE ||
            frameId - lastLoggedFrameId >= EDGE_MODE_LOG_INTERVAL_FRAMES
        if (shouldLog) {
            Log.i(
                EDGE_MODE_LOG_TAG,
                "EDGE MODE FRAME SEEN: frameId=$frameId threshold=${threshold.coerceIn(0f, 1f)} " +
                    "bitmapId=$latestBitmapIdentity request=$requestSequence",
            )
            lastLoggedFrameId = frameId
        }
    }

    LaunchedEffect(Unit) {
        var lastProcessStartedAtMs = 0L
        while (isActive) {
            val currentBitmap = latestBitmap
            val currentFrameId = latestFrameId
            val currentThreshold = latestThreshold.coerceIn(0f, 1f)
            val currentBitmapId = latestBitmapIdentity
            val targetSequence = requestSequence
            if (currentBitmap == null || currentBitmap.isRecycled || currentFrameId == null) {
                if (edgeMask != null) {
                    edgeMask = null
                }
                delay(EDGE_MODE_IDLE_POLL_INTERVAL_MS)
                continue
            }
            if (targetSequence == 0L || targetSequence == processedSequence) {
                delay(EDGE_MODE_IDLE_POLL_INTERVAL_MS)
                continue
            }

            val elapsedSinceLastStartMs = SystemClock.elapsedRealtime() - lastProcessStartedAtMs
            val remainingThrottleMs = (EDGE_MODE_PROCESS_INTERVAL_MS - elapsedSinceLastStartMs).coerceAtLeast(0L)
            if (remainingThrottleMs > 0L) {
                delay(remainingThrottleMs)
            }

            val processingSequence = requestSequence
            val processingBitmap = latestBitmap
            val processingFrameId = latestFrameId
            val processingThreshold = latestThreshold.coerceIn(0f, 1f)
            val processingBitmapId = latestBitmapIdentity
            if (
                processingSequence == 0L ||
                processingSequence == processedSequence ||
                processingBitmap == null ||
                processingBitmap.isRecycled ||
                processingFrameId == null
            ) {
                delay(EDGE_MODE_IDLE_POLL_INTERVAL_MS)
                continue
            }

            val shouldLog = lastLoggedFrameId == Long.MIN_VALUE ||
                processingFrameId - lastLoggedFrameId >= EDGE_MODE_LOG_INTERVAL_FRAMES
            if (shouldLog) {
                Log.i(
                    EDGE_MODE_LOG_TAG,
                    "EDGE MODE PROCESS START: frameId=$processingFrameId threshold=$processingThreshold " +
                        "bitmapId=$processingBitmapId request=$processingSequence",
                )
            }
            lastProcessStartedAtMs = SystemClock.elapsedRealtime()
            val processedMask = try {
                withContext(Dispatchers.Default) {
                    buildVisibleEdgeMaskBitmap(
                        sourceBitmap = processingBitmap,
                        threshold = processingThreshold,
                    )?.asImageBitmap()
                }
            } catch (error: Throwable) {
                Log.w(
                    EDGE_MODE_LOG_TAG,
                    "EDGE MODE ERROR: frameId=$processingFrameId threshold=$processingThreshold request=$processingSequence",
                    error,
                )
                null
            }
            if (processingSequence != requestSequence) {
                if (shouldLog) {
                    Log.i(
                        EDGE_MODE_LOG_TAG,
                        "EDGE MODE PROCESS CANCEL stale: frameId=$processingFrameId request=$processingSequence " +
                            "latestRequest=$requestSequence",
                    )
                }
                continue
            }
            edgeMask = processedMask
            processedSequence = processingSequence
            if (shouldLog) {
                Log.i(
                    EDGE_MODE_LOG_TAG,
                    "EDGE MODE PROCESS COMPLETE: frameId=$processingFrameId threshold=$processingThreshold " +
                        "updated=${processedMask != null}",
                )
                Log.i(
                    EDGE_MODE_LOG_TAG,
                    "EDGE MODE OUTPUT SWAP: frameId=$processingFrameId request=$processingSequence " +
                        "bitmapId=$processingBitmapId",
                )
            }
        }
    }
    return edgeMask
}

private fun buildVisibleEdgeMaskBitmap(
    sourceBitmap: Bitmap,
    threshold: Float,
): Bitmap? {
    if (sourceBitmap.width <= 2 || sourceBitmap.height <= 2 || sourceBitmap.isRecycled) {
        return null
    }

    val workingBitmap = snapshotSourceBitmapForEdgeMode(sourceBitmap) ?: return null
    val targetWidth = workingBitmap.width
    val targetHeight = workingBitmap.height
    val pixels = IntArray(targetWidth * targetHeight)
    val luma = IntArray(targetWidth * targetHeight)
    val output = IntArray(targetWidth * targetHeight)
    workingBitmap.getPixels(pixels, 0, targetWidth, 0, 0, targetWidth, targetHeight)

    for (index in pixels.indices) {
        val color = pixels[index]
        luma[index] = (
            (AndroidColor.red(color) * 77) +
                (AndroidColor.green(color) * 150) +
                (AndroidColor.blue(color) * 29)
            ) shr 8
    }

    val normalizedThreshold = threshold.coerceIn(0f, 1f)
    val thresholdMagnitude = 70f + (normalizedThreshold * 420f)
    val normalizationCeiling = 1320f

    for (y in 1 until targetHeight - 1) {
        for (x in 1 until targetWidth - 1) {
            val index = y * targetWidth + x
            val gx = (
                -luma[index - targetWidth - 1] + luma[index - targetWidth + 1] -
                    (2 * luma[index - 1]) + (2 * luma[index + 1]) -
                    luma[index + targetWidth - 1] + luma[index + targetWidth + 1]
                )
            val gy = (
                luma[index - targetWidth - 1] + (2 * luma[index - targetWidth]) + luma[index - targetWidth + 1] -
                    luma[index + targetWidth - 1] - (2 * luma[index + targetWidth]) - luma[index + targetWidth + 1]
                )
            val magnitude = abs(gx) + abs(gy)
            val normalized = ((magnitude - thresholdMagnitude) / (normalizationCeiling - thresholdMagnitude))
                .coerceIn(0f, 1f)
            output[index] = composeAmberEdgePixel(
                edgeStrength = (normalized * EDGE_MODE_RESPONSE_GAIN).coerceIn(0f, 1f),
            )
        }
    }

    val resultBitmap = Bitmap.createBitmap(targetWidth, targetHeight, Bitmap.Config.ARGB_8888).apply {
        setPixels(output, 0, targetWidth, 0, 0, targetWidth, targetHeight)
    }
    if (!workingBitmap.isRecycled) {
        workingBitmap.recycle()
    }
    return resultBitmap
}

private fun snapshotSourceBitmapForEdgeMode(
    sourceBitmap: Bitmap,
): Bitmap? {
    if (sourceBitmap.width <= 2 || sourceBitmap.height <= 2 || sourceBitmap.isRecycled) {
        return null
    }
    val targetWidth = minOf(sourceBitmap.width, EDGE_MODE_MAX_SOURCE_WIDTH)
    val targetHeight = ((sourceBitmap.height.toFloat() / sourceBitmap.width.toFloat()) * targetWidth)
        .roundToInt()
        .coerceAtLeast(1)
    return if (sourceBitmap.width == targetWidth && sourceBitmap.height == targetHeight) {
        sourceBitmap.copy(Bitmap.Config.ARGB_8888, false)
    } else {
        Bitmap.createScaledBitmap(sourceBitmap, targetWidth, targetHeight, true)
    }
}

private fun composeAmberEdgePixel(
    edgeStrength: Float,
): Int {
    val intensity = edgeStrength.coerceIn(0f, 1f)
    val red = (
        EDGE_MODE_BACKGROUND_RED +
            (EDGE_MODE_AMBER_RED * intensity)
        ).roundToInt().coerceIn(0, 255)
    val green = (
        EDGE_MODE_BACKGROUND_GREEN +
            (EDGE_MODE_AMBER_GREEN * intensity)
        ).roundToInt().coerceIn(0, 255)
    val blue = (
        EDGE_MODE_BACKGROUND_BLUE +
            (EDGE_MODE_AMBER_BLUE * intensity)
        ).roundToInt().coerceIn(0, 255)
    return AndroidColor.argb(255, red, green, blue)
}
