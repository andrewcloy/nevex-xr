package com.nevex.xr.nativeapp.stream

import android.util.Log
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicBoolean

private const val HOT_TARGET_LOG_TAG = "NevexXrStream"

private object ThermalHotspotLogFlags {
    val missingThermalFrame = AtomicBoolean(false)
    val missingHotspotAnnotations = AtomicBoolean(false)
    val emptyHotspotAnnotations = AtomicBoolean(false)
    val invalidHotspotAnnotations = AtomicBoolean(false)
    val parsedHotspotAnnotations = AtomicBoolean(false)
}

internal fun parseThermalHotspots(
    payload: JSONObject,
): List<ThermalHotspotAnnotation> {
    val thermalFrame = payload.optJSONObject("thermalFrame")
    if (thermalFrame == null) {
        if (ThermalHotspotLogFlags.missingThermalFrame.compareAndSet(false, true)) {
            Log.i(HOT_TARGET_LOG_TAG, "stereo_frame payload missing thermalFrame; hotspot metadata unavailable.")
        }
        return emptyList()
    }

    if (!thermalFrame.has("hotspotAnnotations")) {
        if (ThermalHotspotLogFlags.missingHotspotAnnotations.compareAndSet(false, true)) {
            Log.i(HOT_TARGET_LOG_TAG, "thermalFrame present without hotspotAnnotations.")
        }
        return emptyList()
    }

    val hotspotArray = thermalFrame.optJSONArray("hotspotAnnotations")
    if (hotspotArray == null) {
        if (ThermalHotspotLogFlags.invalidHotspotAnnotations.compareAndSet(false, true)) {
            Log.w(HOT_TARGET_LOG_TAG, "thermalFrame.hotspotAnnotations was present but not an array.")
        }
        return emptyList()
    }

    if (hotspotArray.length() == 0) {
        if (ThermalHotspotLogFlags.emptyHotspotAnnotations.compareAndSet(false, true)) {
            Log.i(HOT_TARGET_LOG_TAG, "thermalFrame.hotspotAnnotations arrived but was empty.")
        }
        return emptyList()
    }

    var invalidEntryCount = 0
    return buildList(hotspotArray.length()) {
        for (index in 0 until hotspotArray.length()) {
            val hotspotObject = hotspotArray.optJSONObject(index)
            if (hotspotObject == null) {
                invalidEntryCount += 1
                continue
            }
            val normalizedX = hotspotObject.optFloatOrNull("normalizedX")
            if (normalizedX == null) {
                invalidEntryCount += 1
                continue
            }
            val normalizedY = hotspotObject.optFloatOrNull("normalizedY")
            if (normalizedY == null) {
                invalidEntryCount += 1
                continue
            }
            if (!normalizedX.isFinite() || !normalizedY.isFinite()) {
                invalidEntryCount += 1
                continue
            }
            add(
                ThermalHotspotAnnotation(
                    id = hotspotObject.optString("id")
                        .takeIf { it.isNotBlank() }
                        ?: "thermal_hotspot_$index",
                    normalizedX = normalizedX.coerceIn(0f, 1f),
                    normalizedY = normalizedY.coerceIn(0f, 1f),
                    normalizedRadius = hotspotObject.optFloatOrNull("normalizedRadius")
                        ?.coerceIn(0.01f, 0.35f),
                    normalizedBoxWidth = hotspotObject.optFloatOrNull("normalizedBoxWidth")
                        ?.coerceIn(0.04f, 0.65f),
                    normalizedBoxHeight = hotspotObject.optFloatOrNull("normalizedBoxHeight")
                        ?.coerceIn(0.04f, 0.65f),
                    label = hotspotObject.optString("label").takeIf { it.isNotBlank() },
                    temperatureC = hotspotObject.optFloatOrNull("temperatureC"),
                    intensityNormalized = hotspotObject.optFloatOrNull("intensityNormalized")
                        ?.coerceIn(0f, 1f),
                ),
            )
        }
    }.also { parsedHotspots ->
        if (parsedHotspots.isNotEmpty()) {
            if (ThermalHotspotLogFlags.parsedHotspotAnnotations.compareAndSet(false, true)) {
                Log.i(
                    HOT_TARGET_LOG_TAG,
                    "Parsed live hotspot metadata: raw=${hotspotArray.length()} parsed=${parsedHotspots.size}.",
                )
            }
        } else if (
            invalidEntryCount > 0 &&
            ThermalHotspotLogFlags.invalidHotspotAnnotations.compareAndSet(false, true)
        ) {
            Log.w(
                HOT_TARGET_LOG_TAG,
                "thermalFrame.hotspotAnnotations arrived but contained no parseable entries: raw=${hotspotArray.length()} invalid=$invalidEntryCount.",
            )
        }
    }
}
