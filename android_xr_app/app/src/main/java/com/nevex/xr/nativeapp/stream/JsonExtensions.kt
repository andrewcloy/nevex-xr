package com.nevex.xr.nativeapp.stream

import android.util.Log
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicBoolean

private const val TIMING_FIELD_DIAGNOSTIC_TAG = "NevexXrStream"
private val stereoFramePayloadShapeLogged = AtomicBoolean(false)

internal fun JSONObject.optLongOrNull(name: String): Long? {
    if (!has(name)) {
        return null
    }
    return optLong(name)
}

internal fun JSONObject.optFloatOrNull(name: String): Float? {
    if (!has(name) || isNull(name)) {
        return null
    }
    val value = optDouble(name)
    return value
        .takeIf(Double::isFinite)
        ?.toFloat()
}

internal fun maybeLogStereoFramePayloadShape(payload: JSONObject) {
    if (!stereoFramePayloadShapeLogged.compareAndSet(false, true)) {
        return
    }
    val payloadKeys = payload.sortedKeyList()
    val nestedEntries = payloadKeys.mapNotNull { key ->
        payload.optJSONObject(key)?.let { nested ->
            "$key={${nested.sortedKeyList().joinToString(",")}}"
        } ?: payload.optJSONArray(key)?.let { array ->
            "$key=[array:${array.length()}]"
        }
    }
    Log.i(
        TIMING_FIELD_DIAGNOSTIC_TAG,
        "stereo_frame payload key audit: payloadKeys=[${payloadKeys.joinToString(",")}] " +
            "directTimingFields=capturePtsMs:${payload.has("capturePtsMs")}," +
            "previewReceivedMs:${payload.has("previewReceivedMs")}," +
            "senderSocketSendAtMs:${payload.has("senderSocketSendAtMs")} " +
            "nested=${if (nestedEntries.isEmpty()) "none" else nestedEntries.joinToString("; ")}",
    )
}

private fun JSONObject.sortedKeyList(): List<String> {
    val keys = mutableListOf<String>()
    val iterator = keys()
    while (iterator.hasNext()) {
        keys += iterator.next()
    }
    return keys.sorted()
}
