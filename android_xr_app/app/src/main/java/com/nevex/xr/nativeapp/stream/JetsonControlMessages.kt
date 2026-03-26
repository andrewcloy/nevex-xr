package com.nevex.xr.nativeapp.stream

import org.json.JSONObject
import kotlin.math.abs

private const val CONTROL_FLOAT_EPSILON = 0.001f

enum class JetsonControlMode(
    val wireValue: String,
) {
    Normal("NORMAL"),
    EdgeDetect("EDGE_DETECT"),
    ThermalOverlay("THERMAL_OVERLAY"),
    ThermalOnly("THERMAL_ONLY"),
}

internal data class JetsonControlState(
    val mode: JetsonControlMode? = null,
    val brightness: Float? = null,
    val gain: Float? = null,
    val edgeThreshold: Float? = null,
)

internal data class JetsonControlPatch(
    val mode: JetsonControlMode? = null,
    val brightness: Float? = null,
    val gain: Float? = null,
    val edgeThreshold: Float? = null,
) {
    fun isEmpty(): Boolean {
        return mode == null && brightness == null && gain == null && edgeThreshold == null
    }

    fun merge(other: JetsonControlPatch): JetsonControlPatch {
        return JetsonControlPatch(
            mode = other.mode ?: mode,
            brightness = other.brightness ?: brightness,
            gain = other.gain ?: gain,
            edgeThreshold = other.edgeThreshold ?: edgeThreshold,
        )
    }

    fun toJsonObject(): JSONObject {
        val jsonObject = JSONObject()
            .put("type", "control")
        mode?.let { jsonObject.put("mode", it.wireValue) }
        brightness?.let { jsonObject.put("brightness", it.toDouble()) }
        gain?.let { jsonObject.put("gain", it.toDouble()) }
        edgeThreshold?.let { jsonObject.put("edge_threshold", it.toDouble()) }
        return jsonObject
    }
}

internal fun JetsonControlState.withMode(mode: JetsonControlMode): JetsonControlState {
    return copy(mode = mode)
}

internal fun JetsonControlState.withBrightness(brightness: Float): JetsonControlState {
    return copy(brightness = brightness.coerceIn(0.5f, 2.0f))
}

internal fun JetsonControlState.withGain(gain: Float): JetsonControlState {
    return copy(gain = gain.coerceIn(0.5f, 3.0f))
}

internal fun JetsonControlState.withEdgeThreshold(edgeThreshold: Float): JetsonControlState {
    return copy(edgeThreshold = edgeThreshold.coerceIn(0.0f, 1.0f))
}

internal fun JetsonControlState.diffPatchComparedTo(
    previousState: JetsonControlState?,
    forceAllFields: Boolean,
): JetsonControlPatch {
    if (forceAllFields || previousState == null) {
        return JetsonControlPatch(
            mode = mode,
            brightness = brightness,
            gain = gain,
            edgeThreshold = edgeThreshold,
        )
    }
    return JetsonControlPatch(
        mode = mode.takeIf { it != null && it != previousState.mode },
        brightness = brightness.takeIf { current ->
            current != null && previousState.brightness.shouldSendControlFloat(current)
        },
        gain = gain.takeIf { current ->
            current != null && previousState.gain.shouldSendControlFloat(current)
        },
        edgeThreshold = edgeThreshold.takeIf { current ->
            current != null && previousState.edgeThreshold.shouldSendControlFloat(current)
        },
    )
}

internal fun JetsonControlState.toDebugString(): String {
    return "mode=${mode?.wireValue ?: "-"} " +
        "brightness=${brightness ?: "-"} " +
        "gain=${gain ?: "-"} " +
        "edgeThreshold=${edgeThreshold ?: "-"}"
}

private fun Float?.shouldSendControlFloat(nextValue: Float): Boolean {
    return this == null || abs(this - nextValue) > CONTROL_FLOAT_EPSILON
}
