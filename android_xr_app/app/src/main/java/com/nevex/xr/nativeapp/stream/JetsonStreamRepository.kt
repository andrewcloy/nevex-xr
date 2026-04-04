package com.nevex.xr.nativeapp.stream

import android.os.Process as AndroidProcess
import android.os.SystemClock
import android.util.Log
import com.nevex.xr.nativeapp.PresenterExperimentMode
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExecutorCoroutineDispatcher
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.json.JSONObject
import java.io.Closeable
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.sqrt

class JetsonStreamRepository(
    decodeDispatcher: CoroutineDispatcher? = null,
) : Closeable {
    private data class PresentPathUiSnapshot(
        val presentationFps: Float?,
        val presentationLatencyMs: Float?,
        val receiveToPresentationLatencyMs: Float?,
    )

    private data class WebSocketTraceSession(
        val generation: Long,
        val endpointUrl: String,
        val connectRequestedAtElapsedNanos: Long,
        var socketOpenAtElapsedNanos: Long? = null,
        var firstCapabilitiesAtElapsedNanos: Long? = null,
        var firstCapabilitiesStereoFormatNote: String? = null,
        var firstTransportStatusAtElapsedNanos: Long? = null,
        var firstTransportState: String? = null,
        var firstTransportStatusText: String? = null,
        var firstSourceStatusAtElapsedNanos: Long? = null,
        var firstSourceState: String? = null,
        var firstSourceStatusText: String? = null,
        var firstBinaryReceiptAtElapsedNanos: Long? = null,
        var firstBinarySizeBytes: Int? = null,
        var firstBinaryDecodeAttemptAtElapsedNanos: Long? = null,
        var firstBinaryDecodeSucceededAtElapsedNanos: Long? = null,
        var firstBinaryFrameId: Long? = null,
        var firstBinaryDecodeError: String? = null,
        var appInitiatedCloseAtElapsedNanos: Long? = null,
        var appInitiatedCloseReason: String? = null,
    )

    private companion object {
        const val TAG = "NevexXrStream"
        const val PERFORMANCE_LOG_INTERVAL_FRAMES = 300L
        const val MAX_BUFFERED_BINARY_FRAMES = 1
        const val FIRST_FRAME_ACTIVATION_TIMEOUT_MS = 3_500L
        const val HEALTHY_STARTUP_FIRST_FRAME_GRACE_MS = 500L
        const val SOCKET_RECONNECT_DELAY_MS = 1_000L
        const val ZOMBIE_SESSION_RECONNECT_DELAY_MS = 2_000L
        const val MAX_SOCKET_TRACE_SESSIONS = 8
        const val PRESENT_STALL_THRESHOLD_NANOS = 30_000_000L
        const val QUEUE_SPIKE_CORRELATION_THRESHOLD_NANOS = 8_000_000L
        const val IDLE_GAP_CORRELATION_THRESHOLD_NANOS = 4_000_000L
        const val PRESENT_INTERVAL_HISTOGRAM_MAX_BUCKET_MS = 50
        const val MAX_PENDING_STEREO_PAIR_SAMPLES = 128
        const val CONTROL_SLIDER_DEBOUNCE_MS = 150L
        const val MAX_ACCEPTABLE_FRAME_STALENESS_MS = 1_000L

        fun createDecodeDispatcher(): ExecutorCoroutineDispatcher {
            return Executors.newSingleThreadExecutor { runnable ->
                Thread(
                    {
                        try {
                            AndroidProcess.setThreadPriority(
                                AndroidProcess.THREAD_PRIORITY_DEFAULT +
                                    AndroidProcess.THREAD_PRIORITY_MORE_FAVORABLE,
                            )
                        } catch (_: Throwable) {
                            // Best-effort only; continue even if priority cannot be changed.
                        }
                        runnable.run()
                    },
                    "NevexXrDecode",
                ).apply {
                    isDaemon = true
                }
            }.asCoroutineDispatcher()
        }
    }

    private data class QueuedBinaryFrame(
        val bytes: ByteArray,
        val receivedAtElapsedNanos: Long,
        val androidReceiveWallClockMs: Long,
        val generation: Long,
        val frameId: Long,
        val senderSocketSendAtMs: Long?,
        val previewReceivedMs: Long?,
        val capturePtsMs: Long?,
        val enqueueSequence: Long,
    )

    private enum class QueueDropStage(
        val diagnosticsLabel: String,
    ) {
        PreDecodeBufferFullEviction("pre-decode-buffer-full-eviction"),
        PreDecodeSupersededByNewerFrame("pre-decode-superseded-by-newer-frame"),
    }

    private val okHttpClient = OkHttpClient.Builder()
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .retryOnConnectionFailure(true)
        .build()

    private val ownedDecodeDispatcher = decodeDispatcher?.let { null } ?: createDecodeDispatcher()
    private val decodeDispatcher = decodeDispatcher ?: ownedDecodeDispatcher!!
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val binaryFrameDecoder = JetsonBinaryFrameDecoder()
    private val jsonStereoFrameDecoder = JetsonJsonStereoFrameDecoder()
    private val receiveRateMeter = FrameRateMeter()
    private val binaryEnqueueRateMeter = FrameRateMeter()
    private val binaryDecodeRateMeter = FrameRateMeter()
    private val bufferedBinaryFrames = ArrayDeque<QueuedBinaryFrame>(MAX_BUFFERED_BINARY_FRAMES)
    private val bufferedBinaryFramesLock = Any()
    private val binaryDrainRunning = AtomicBoolean(false)
    private val binaryEnqueueSequence = AtomicLong(0L)
    private val instrumentationEnabled = AtomicBoolean(false)
    private val queuedFrameDropCount = AtomicLong(0L)
    private val droppedFrameCount = AtomicLong(0L)
    private val lastPublishedFrameId = AtomicLong(-1L)
    private val lastPresentedFrameId = AtomicLong(-1L)
    private val lastPerformanceLogFrameId = AtomicLong(-1L)
    private val frameStateGeneration = AtomicLong(0L)
    private val firstQueueDropLogged = AtomicBoolean(false)
    private val lastQueueDropStage = AtomicReference<QueueDropStage?>(null)
    private val binaryFrameReceiveCount = AtomicLong(0L)
    private val binaryFrameDecodeStartCount = AtomicLong(0L)
    private val binaryFramePublishCount = AtomicLong(0L)
    private val bufferFullEvictionDropCount = AtomicLong(0L)
    private val overwriteDropCount = AtomicLong(0L)
    private val minimumObservedFrameTransportAgeMs = AtomicLong(Long.MAX_VALUE)
    private val lastBufferedFrameCount = AtomicLong(0L)
    private val totalBufferedFrameCount = AtomicLong(0L)
    private val bufferedFrameSampleCount = AtomicLong(0L)
    private val maxBufferedFrameCount = AtomicLong(0L)
    private val decodeIdleGapSampleCount = AtomicLong(0L)
    private val lastDecodeIdleGapNanos = AtomicLong(0L)
    private val totalDecodeIdleGapNanos = AtomicLong(0L)
    private val maxDecodeIdleGapNanos = AtomicLong(0L)
    private val bufferNonEmptyWhileDecodeIdleSinceNanos = AtomicLong(0L)
    private val lastBinaryQueueWaitNanos = AtomicLong(0L)
    private val totalBinaryQueueWaitNanos = AtomicLong(0L)
    private val maxBinaryQueueWaitNanos = AtomicLong(0L)
    private val lastDecodeToFrameStatePublishNanos = AtomicLong(0L)
    private val totalDecodeToFrameStatePublishNanos = AtomicLong(0L)
    private val maxDecodeToFrameStatePublishNanos = AtomicLong(0L)
    private val decodeToFrameStatePublishSampleCount = AtomicLong(0L)
    private val lastFrameStatePublishNanos = AtomicLong(0L)
    private val totalFrameStatePublishNanos = AtomicLong(0L)
    private val maxFrameStatePublishNanos = AtomicLong(0L)
    private val lastSnapshotUpdateNanos = AtomicLong(0L)
    private val totalSnapshotUpdateNanos = AtomicLong(0L)
    private val maxSnapshotUpdateNanos = AtomicLong(0L)
    private val lastPublishWorkNanos = AtomicLong(0L)
    private val totalPublishWorkNanos = AtomicLong(0L)
    private val maxPublishWorkNanos = AtomicLong(0L)
    private val presentPathMetrics = PresentPathMetricsTracker()
    @Volatile
    private var lastBinaryEnqueueFps: Float? = null
    @Volatile
    private var lastBinaryDecodeFps: Float? = null
    @Volatile
    private var currentPresenterExperimentMode = PresenterExperimentMode.NormalBitmap

    private val _snapshot = MutableStateFlow(JetsonStreamSnapshot())
    val snapshot: StateFlow<JetsonStreamSnapshot> = _snapshot.asStateFlow()

    private val _frameState = MutableStateFlow(StereoRenderableFrame())
    val frameState: StateFlow<StereoRenderableFrame> = _frameState.asStateFlow()

    private var activeSocket: WebSocket? = null
    private var connectionGeneration: Long = 0L
    private var firstFrameActivationWatchdogJob: Job? = null
    private var pendingZombieSessionReconnectJob: Job? = null
    private var pendingControlDebounceJob: Job? = null
    private val webSocketTraceSessionsLock = Any()
    private val webSocketTraceSessions = LinkedHashMap<Long, WebSocketTraceSession>()
    private val controlMessageLock = Any()
    private var desiredControlState = JetsonControlState()
    private var pendingControlPatch = JetsonControlPatch()
    private var lastSentControlState = JetsonControlState()
    private var lastControlSendGeneration = -1L

    fun connect(endpoint: JetsonEndpoint) {
        cancelPendingZombieSessionReconnect()
        val generation = connectionGeneration + 1L
        openSocket(
            endpoint = endpoint,
            generation = generation,
            reason = "connect",
            resetStreamState = true,
        )
    }

    fun disconnect() {
        cancelFirstFrameActivationWatchdog()
        cancelPendingZombieSessionReconnect()
        cancelPendingControlDebounce()
        noteAppInitiatedSocketCancel(
            generation = connectionGeneration,
            reason = "disconnect_requested",
        )
        connectionGeneration += 1L
        closeActiveSocket()
        resetFrameState(reason = "disconnect")
        Log.i(TAG, "Disconnect requested")
        _snapshot.update {
            it.copy(
                connected = false,
                lifecycle = JetsonLifecycle.Disconnected,
                lifecycleText = "Disconnected",
                statusText = "Connect to resume the live stereo view.",
                sourceHealthText = "Disconnected",
                hasLiveFrame = false,
                lastError = null,
            )
        }
    }

    fun setInstrumentationEnabled(enabled: Boolean) {
        instrumentationEnabled.set(enabled)
        presentPathMetrics.reset()
        if (enabled) {
            lastPresentedFrameId.set(-1L)
            lastPerformanceLogFrameId.set(-1L)
        }
        _frameState.update {
            it.copy(
                decodeTimeMs = if (enabled) it.decodeTimeMs else null,
                bitmapUpdateTimeMs = if (enabled) it.bitmapUpdateTimeMs else null,
                presentationFps = if (enabled) it.presentationFps else null,
                presentationLatencyMs = if (enabled) it.presentationLatencyMs else null,
                receiveToPresentationLatencyMs = if (enabled) it.receiveToPresentationLatencyMs else null,
            )
        }
    }

    fun setPresenterExperimentMode(mode: PresenterExperimentMode) {
        if (currentPresenterExperimentMode == mode) {
            return
        }
        currentPresenterExperimentMode = mode
        lastPresentedFrameId.set(-1L)
        presentPathMetrics.reset()
        lastPerformanceLogFrameId.set(-1L)
        Log.i(TAG, "Presenter experiment mode switched to ${mode.wireValue}")
    }

    fun recordEyePresenterReceived(event: StereoEyePresenterReceiveEvent) {
        if (!instrumentationEnabled.get()) {
            return
        }
        if (event.experimentMode != currentPresenterExperimentMode) {
            return
        }
        presentPathMetrics.recordPresenterReceive(event)
    }

    fun recordFramePresented(event: StereoEyeFramePresentedEvent) {
        if (!instrumentationEnabled.get()) {
            return
        }
        if (event.experimentMode != currentPresenterExperimentMode) {
            return
        }
        presentPathMetrics.recordFramePresented(event)
        lastPresentedFrameId.set(presentPathMetrics.currentLagAnchorFrameId())
    }

    // Backend control sends intentionally reuse the existing live WebSocket so the trusted
    // stereo receive/render pipeline remains untouched.
    fun sendControlMode(mode: JetsonControlMode) {
        Log.i(
            TAG,
            "DEBUG CONTROL CALL: mode=${mode.wireValue} generation=$connectionGeneration " +
                "socketId=${activeSocket?.let(System::identityHashCode) ?: -1}",
        )
        synchronized(controlMessageLock) {
            desiredControlState = desiredControlState.withMode(mode)
        }
        flushControlPatch(
            patch = JetsonControlPatch(mode = mode),
            reason = "mode",
        )
    }

    fun queueControlBrightness(brightness: Float) {
        Log.i(
            TAG,
            "DEBUG CONTROL CALL: brightness=$brightness generation=$connectionGeneration " +
                "socketId=${activeSocket?.let(System::identityHashCode) ?: -1}",
        )
        val patch: JetsonControlPatch
        synchronized(controlMessageLock) {
            desiredControlState = desiredControlState.withBrightness(brightness)
            pendingControlPatch = JetsonControlPatch()
            patch = JetsonControlPatch(brightness = desiredControlState.brightness)
        }
        cancelPendingControlDebounce()
        Log.i(TAG, "FORCE CONTROL IMMEDIATE: brightness patch=${patch.toJsonObject()}")
        flushControlPatch(
            patch = patch,
            reason = "brightness_immediate",
        )
    }

    fun queueControlGain(gain: Float) {
        Log.i(
            TAG,
            "DEBUG CONTROL CALL: gain=$gain generation=$connectionGeneration " +
                "socketId=${activeSocket?.let(System::identityHashCode) ?: -1}",
        )
        val patch: JetsonControlPatch
        synchronized(controlMessageLock) {
            desiredControlState = desiredControlState.withGain(gain)
            pendingControlPatch = JetsonControlPatch()
            patch = JetsonControlPatch(gain = desiredControlState.gain)
        }
        cancelPendingControlDebounce()
        Log.i(TAG, "FORCE CONTROL IMMEDIATE: gain patch=${patch.toJsonObject()}")
        flushControlPatch(
            patch = patch,
            reason = "gain_immediate",
        )
    }

    fun queueControlEdgeThreshold(edgeThreshold: Float) {
        Log.i(
            TAG,
            "DEBUG CONTROL CALL: edge_threshold=$edgeThreshold generation=$connectionGeneration " +
                "socketId=${activeSocket?.let(System::identityHashCode) ?: -1}",
        )
        val patch: JetsonControlPatch
        synchronized(controlMessageLock) {
            desiredControlState = desiredControlState.withEdgeThreshold(edgeThreshold)
            pendingControlPatch = JetsonControlPatch()
            patch = JetsonControlPatch(edgeThreshold = desiredControlState.edgeThreshold)
        }
        cancelPendingControlDebounce()
        Log.i(TAG, "FORCE CONTROL IMMEDIATE: edge_threshold patch=${patch.toJsonObject()}")
        flushControlPatch(
            patch = patch,
            reason = "edge_threshold_immediate",
        )
    }

    fun requestBackendSnapshot() {
        Log.i(
            TAG,
            "DEBUG CONTROL CALL: snapshot generation=$connectionGeneration " +
                "socketId=${activeSocket?.let(System::identityHashCode) ?: -1}",
        )
        sendOutboundJson(
            message = JSONObject().put("type", "snapshot"),
            reason = "snapshot",
        )
    }

    override fun close() {
        disconnect()
        scope.cancel()
        ownedDecodeDispatcher?.close()
        okHttpClient.dispatcher.executorService.shutdown()
        okHttpClient.connectionPool.evictAll()
    }

    private fun scheduleDebouncedControlFlush() {
        cancelPendingControlDebounce()
        val scheduledPatch = synchronized(controlMessageLock) { pendingControlPatch }
        Log.i(
            TAG,
            "DEBUG CONTROL DEBOUNCE scheduled: reason=slider patch=${scheduledPatch.toJsonObject()} " +
                "delayMs=$CONTROL_SLIDER_DEBOUNCE_MS generation=$connectionGeneration",
        )
        pendingControlDebounceJob = scope.launch {
            delay(CONTROL_SLIDER_DEBOUNCE_MS)
            val patch = synchronized(controlMessageLock) {
                pendingControlPatch.also {
                    pendingControlPatch = JetsonControlPatch()
                }
            }
            Log.i(
                TAG,
                "DEBUG CONTROL DEBOUNCE flush: patch=${patch.toJsonObject()} generation=$connectionGeneration",
            )
            flushControlPatch(
                patch = patch,
                reason = "debounced_slider",
            )
        }
    }

    private fun cancelPendingControlDebounce() {
        pendingControlDebounceJob?.cancel()
        pendingControlDebounceJob = null
    }

    private fun flushDesiredControlStateForCurrentConnection(reason: String) {
        val patch = synchronized(controlMessageLock) {
            JetsonControlPatch(
                mode = desiredControlState.mode,
                brightness = desiredControlState.brightness,
                gain = desiredControlState.gain,
                edgeThreshold = desiredControlState.edgeThreshold,
            )
        }
        flushControlPatch(
            patch = patch,
            reason = reason,
        )
    }

    private fun flushControlPatch(
        patch: JetsonControlPatch,
        reason: String,
    ) {
        if (patch.isEmpty()) {
            Log.i(TAG, "DEBUG CONTROL SKIP: empty patch reason=$reason generation=$connectionGeneration")
            return
        }
        Log.i(
            TAG,
            "FORCE CONTROL FLUSH: reason=$reason patch=${patch.toJsonObject()} generation=$connectionGeneration",
        )
        if (sendOutboundJson(message = patch.toJsonObject(), reason = reason)) {
            synchronized(controlMessageLock) {
                lastSentControlState = lastSentControlState.applyPatch(patch)
                lastControlSendGeneration = connectionGeneration
            }
            Log.i(
                TAG,
                "DEBUG CONTROL COMMIT: reason=$reason generation=$connectionGeneration " +
                    "state=${lastSentControlState.toDebugString()}",
            )
        } else {
            synchronized(controlMessageLock) {
                pendingControlPatch = pendingControlPatch.merge(patch)
            }
            Log.w(
                TAG,
                "DEBUG CONTROL REQUEUE: reason=$reason generation=$connectionGeneration " +
                    "patch=${patch.toJsonObject()}",
            )
        }
    }

    private fun sendOutboundJson(
        message: JSONObject,
        reason: String,
    ): Boolean {
        val payload = message.toString()
        Log.i(TAG, "FORCE SEND ATTEMPT: $payload")
        val socket = activeSocket
        Log.i(
            TAG,
            "FORCE SEND CALLED: socket=$socket generation=$connectionGeneration " +
                "connectedFlag=${_snapshot.value.connected}",
        )
        val connectedFlag = _snapshot.value.connected
        Log.i(
            TAG,
            "DEBUG SEND: $payload reason=$reason generation=$connectionGeneration " +
                "socketId=${socket?.let(System::identityHashCode) ?: -1} connectedFlag=$connectedFlag",
        )
        val sent = socket?.send(payload) == true
        if (sent) {
            Log.i(
                TAG,
                "DEBUG SEND RESULT: success reason=$reason generation=$connectionGeneration " +
                    "socketId=${socket?.let(System::identityHashCode) ?: -1}",
            )
            Log.i(TAG, "Outbound $reason: $payload")
        } else {
            Log.w(
                TAG,
                "DEBUG SEND RESULT: failure reason=$reason generation=$connectionGeneration " +
                    "socketId=${socket?.let(System::identityHashCode) ?: -1} connectedFlag=$connectedFlag",
            )
            Log.w(TAG, "Outbound $reason failed to queue")
        }
        return sent
    }

    private fun closeActiveSocket() {
        clearBufferedBinaryFrames()
        binaryDrainRunning.set(false)
        activeSocket?.cancel()
        activeSocket = null
    }

    private fun startWebSocketTraceSession(
        endpoint: JetsonEndpoint,
        generation: Long,
    ) {
        val startedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation] = WebSocketTraceSession(
                generation = generation,
                endpointUrl = endpoint.toWebSocketUrl(),
                connectRequestedAtElapsedNanos = startedAtElapsedNanos,
            )
            while (webSocketTraceSessions.size > MAX_SOCKET_TRACE_SESSIONS) {
                val oldestGeneration = webSocketTraceSessions.entries.firstOrNull()?.key ?: break
                webSocketTraceSessions.remove(oldestGeneration)
            }
        }
        logWebSocketTraceEvent(
            generation = generation,
            event = "connect_requested",
            atElapsedNanos = startedAtElapsedNanos,
            details = "url=${endpoint.toWebSocketUrl()}",
        )
    }

    private fun logWebSocketTraceEvent(
        generation: Long,
        event: String,
        atElapsedNanos: Long,
        details: String,
    ) {
        val traceSession = synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]
        }
        val sinceConnectMs = traceSession?.connectRequestedAtElapsedNanos?.let { startedAt ->
            formatMetric(nanosToMilliseconds((atElapsedNanos - startedAt).coerceAtLeast(0L)))
        } ?: "-"
        val sinceOpenMs = traceSession?.socketOpenAtElapsedNanos?.let { openedAt ->
            formatMetric(nanosToMilliseconds((atElapsedNanos - openedAt).coerceAtLeast(0L)))
        } ?: "-"
        val hadBinary = traceSession?.firstBinaryReceiptAtElapsedNanos != null
        val appClosed = traceSession?.appInitiatedCloseAtElapsedNanos != null
        Log.i(
            TAG,
            "WS trace: g=$generation event=$event " +
                "sinceConnectMs=$sinceConnectMs sinceOpenMs=$sinceOpenMs " +
                "hadBinary=$hadBinary appClosed=$appClosed $details",
        )
    }

    private fun noteWebSocketOpened(
        endpoint: JetsonEndpoint,
        generation: Long,
        openedAtElapsedNanos: Long,
    ) {
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]?.let { session ->
                if (session.socketOpenAtElapsedNanos == null) {
                    session.socketOpenAtElapsedNanos = openedAtElapsedNanos
                }
            }
        }
        logWebSocketTraceEvent(
            generation = generation,
            event = "socket_open",
            atElapsedNanos = openedAtElapsedNanos,
            details = "url=${endpoint.toWebSocketUrl()}",
        )
    }

    private fun traceIncomingTextMessage(
        generation: Long,
        message: String,
        receivedAtElapsedNanos: Long,
        stale: Boolean,
    ) {
        val envelope = runCatching { JSONObject(message) }.getOrNull()
        val messageType = envelope?.optString("messageType")
            ?.takeIf(String::isNotBlank)
            ?: "unknown"
        val payload = envelope?.optJSONObject("payload")
        when (messageType) {
            "capabilities" -> noteFirstCapabilities(
                generation = generation,
                receivedAtElapsedNanos = receivedAtElapsedNanos,
                stereoFormatNote = payload?.optStringOrNull("stereoFormatNote"),
            )
            "transport_status" -> noteFirstTransportStatus(
                generation = generation,
                receivedAtElapsedNanos = receivedAtElapsedNanos,
                transportState = payload?.optStringOrNull("transportState"),
                statusText = payload?.optStringOrNull("statusText"),
            )
            "source_status" -> noteFirstSourceStatus(
                generation = generation,
                receivedAtElapsedNanos = receivedAtElapsedNanos,
                sourceState = payload?.optStringOrNull("sourceState"),
                statusText = payload?.optStringOrNull("statusText"),
            )
        }
        if (stale) {
            logWebSocketTraceEvent(
                generation = generation,
                event = "text_message_ignored_stale",
                atElapsedNanos = receivedAtElapsedNanos,
                details = "messageType=$messageType size=${message.toByteArray().size}",
            )
        }
    }

    private fun noteFirstCapabilities(
        generation: Long,
        receivedAtElapsedNanos: Long,
        stereoFormatNote: String?,
    ) {
        var shouldLog = false
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]?.let { session ->
                if (session.firstCapabilitiesAtElapsedNanos == null) {
                    session.firstCapabilitiesAtElapsedNanos = receivedAtElapsedNanos
                    session.firstCapabilitiesStereoFormatNote = stereoFormatNote
                    shouldLog = true
                }
            }
        }
        if (shouldLog) {
            logWebSocketTraceEvent(
                generation = generation,
                event = "first_capabilities",
                atElapsedNanos = receivedAtElapsedNanos,
                details = "stereoFormatNote=${stereoFormatNote.toTraceValue()}",
            )
        }
    }

    private fun noteFirstTransportStatus(
        generation: Long,
        receivedAtElapsedNanos: Long,
        transportState: String?,
        statusText: String?,
    ) {
        var shouldLog = false
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]?.let { session ->
                if (session.firstTransportStatusAtElapsedNanos == null) {
                    session.firstTransportStatusAtElapsedNanos = receivedAtElapsedNanos
                    session.firstTransportState = transportState
                    session.firstTransportStatusText = statusText
                    shouldLog = true
                }
            }
        }
        if (shouldLog) {
            logWebSocketTraceEvent(
                generation = generation,
                event = "first_transport_status",
                atElapsedNanos = receivedAtElapsedNanos,
                details = "transportState=${transportState.toTraceValue()} statusText=${statusText.toTraceValue()}",
            )
        }
    }

    private fun noteFirstSourceStatus(
        generation: Long,
        receivedAtElapsedNanos: Long,
        sourceState: String?,
        statusText: String?,
    ) {
        var shouldLog = false
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]?.let { session ->
                if (session.firstSourceStatusAtElapsedNanos == null) {
                    session.firstSourceStatusAtElapsedNanos = receivedAtElapsedNanos
                    session.firstSourceState = sourceState
                    session.firstSourceStatusText = statusText
                    shouldLog = true
                }
            }
        }
        if (shouldLog) {
            logWebSocketTraceEvent(
                generation = generation,
                event = "first_source_status",
                atElapsedNanos = receivedAtElapsedNanos,
                details = "sourceState=${sourceState.toTraceValue()} statusText=${statusText.toTraceValue()}",
            )
        }
    }

    private fun noteFirstBinaryReceipt(
        generation: Long,
        receivedAtElapsedNanos: Long,
        byteCount: Int,
        stale: Boolean,
    ) {
        var shouldLog = false
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]?.let { session ->
                if (session.firstBinaryReceiptAtElapsedNanos == null) {
                    session.firstBinaryReceiptAtElapsedNanos = receivedAtElapsedNanos
                    session.firstBinarySizeBytes = byteCount
                    shouldLog = true
                }
            }
        }
        if (shouldLog) {
            Log.i(
                TAG,
                "XR FIRST FRAME RECEIVED bytes=$byteCount generation=$generation stale=$stale",
            )
            logWebSocketTraceEvent(
                generation = generation,
                event = "first_binary_websocket_message",
                atElapsedNanos = receivedAtElapsedNanos,
                details = "bytes=$byteCount stale=$stale",
            )
        } else if (stale) {
            logWebSocketTraceEvent(
                generation = generation,
                event = "binary_message_ignored_stale",
                atElapsedNanos = receivedAtElapsedNanos,
                details = "bytes=$byteCount",
            )
        }
    }

    private fun noteFirstBinaryDecodeAttempt(
        generation: Long,
        decodeStartedAtElapsedNanos: Long,
        byteCount: Int,
        queueWaitNanos: Long,
    ) {
        var shouldLog = false
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]?.let { session ->
                if (session.firstBinaryDecodeAttemptAtElapsedNanos == null) {
                    session.firstBinaryDecodeAttemptAtElapsedNanos = decodeStartedAtElapsedNanos
                    shouldLog = true
                }
            }
        }
        if (shouldLog) {
            logWebSocketTraceEvent(
                generation = generation,
                event = "first_binary_decode_attempt",
                atElapsedNanos = decodeStartedAtElapsedNanos,
                details = "bytes=$byteCount queueWaitMs=${formatMetric(nanosToMilliseconds(queueWaitNanos))}",
            )
        }
    }

    private fun noteFirstBinaryDecodeSuccess(
        generation: Long,
        decodeFinishedAtElapsedNanos: Long,
        frameId: Long,
        byteCount: Int,
    ) {
        var shouldLog = false
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]?.let { session ->
                if (session.firstBinaryDecodeSucceededAtElapsedNanos == null) {
                    session.firstBinaryDecodeSucceededAtElapsedNanos = decodeFinishedAtElapsedNanos
                    session.firstBinaryFrameId = frameId
                    shouldLog = true
                }
            }
        }
        if (shouldLog) {
            Log.i(
                TAG,
                "XR FIRST FRAME DECODED frameId=$frameId bytes=$byteCount generation=$generation",
            )
            logWebSocketTraceEvent(
                generation = generation,
                event = "first_binary_decode_success",
                atElapsedNanos = decodeFinishedAtElapsedNanos,
                details = "frameId=$frameId bytes=$byteCount",
            )
        }
    }

    private fun noteFirstBinaryDecodeFailure(
        generation: Long,
        decodeFailedAtElapsedNanos: Long,
        byteCount: Int,
        error: Throwable,
    ) {
        var shouldLog = false
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]?.let { session ->
                if (session.firstBinaryDecodeError == null) {
                    session.firstBinaryDecodeError = error.toTraceValue()
                    shouldLog = true
                }
            }
        }
        if (shouldLog) {
            logWebSocketTraceEvent(
                generation = generation,
                event = "first_binary_decode_failure",
                atElapsedNanos = decodeFailedAtElapsedNanos,
                details = "bytes=$byteCount error=${error.toTraceValue()}",
            )
        }
    }

    private fun noteAppInitiatedSocketCancel(
        generation: Long,
        reason: String,
    ) {
        if (activeSocket == null) {
            return
        }
        val cancelAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
        synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]?.let { session ->
                if (session.appInitiatedCloseAtElapsedNanos == null) {
                    session.appInitiatedCloseAtElapsedNanos = cancelAtElapsedNanos
                    session.appInitiatedCloseReason = reason
                }
            }
        }
        logWebSocketTraceEvent(
            generation = generation,
            event = "app_initiated_socket_cancel",
            atElapsedNanos = cancelAtElapsedNanos,
            details = "reason=${reason.toTraceValue()}",
        )
    }

    private fun resetFrameState(
        reason: String,
    ) {
        val previousFrameState = _frameState.value
        val nextFrameStateGeneration = frameStateGeneration.incrementAndGet()
        receiveRateMeter.reset()
        binaryEnqueueRateMeter.reset()
        binaryDecodeRateMeter.reset()
        queuedFrameDropCount.set(0L)
        droppedFrameCount.set(0L)
        lastPublishedFrameId.set(-1L)
        lastPresentedFrameId.set(-1L)
        lastPerformanceLogFrameId.set(-1L)
        firstQueueDropLogged.set(false)
        lastQueueDropStage.set(null)
        binaryFrameReceiveCount.set(0L)
        binaryFrameDecodeStartCount.set(0L)
        binaryFramePublishCount.set(0L)
        bufferFullEvictionDropCount.set(0L)
        overwriteDropCount.set(0L)
        minimumObservedFrameTransportAgeMs.set(Long.MAX_VALUE)
        lastBufferedFrameCount.set(0L)
        totalBufferedFrameCount.set(0L)
        bufferedFrameSampleCount.set(0L)
        maxBufferedFrameCount.set(0L)
        decodeIdleGapSampleCount.set(0L)
        lastDecodeIdleGapNanos.set(0L)
        totalDecodeIdleGapNanos.set(0L)
        maxDecodeIdleGapNanos.set(0L)
        bufferNonEmptyWhileDecodeIdleSinceNanos.set(0L)
        lastBinaryQueueWaitNanos.set(0L)
        totalBinaryQueueWaitNanos.set(0L)
        maxBinaryQueueWaitNanos.set(0L)
        lastDecodeToFrameStatePublishNanos.set(0L)
        totalDecodeToFrameStatePublishNanos.set(0L)
        maxDecodeToFrameStatePublishNanos.set(0L)
        decodeToFrameStatePublishSampleCount.set(0L)
        lastFrameStatePublishNanos.set(0L)
        totalFrameStatePublishNanos.set(0L)
        maxFrameStatePublishNanos.set(0L)
        lastSnapshotUpdateNanos.set(0L)
        totalSnapshotUpdateNanos.set(0L)
        maxSnapshotUpdateNanos.set(0L)
        lastPublishWorkNanos.set(0L)
        totalPublishWorkNanos.set(0L)
        maxPublishWorkNanos.set(0L)
        binaryEnqueueSequence.set(0L)
        lastBinaryEnqueueFps = null
        lastBinaryDecodeFps = null
        presentPathMetrics.reset()
        clearBufferedBinaryFrames()
        binaryFrameDecoder.resetMetrics()
        jsonStereoFrameDecoder.resetMetrics()
        _frameState.value = StereoRenderableFrame(streamGeneration = nextFrameStateGeneration)
        Log.i(
            TAG,
            "XR RECONNECT RESET stale frame state: reason=$reason " +
                "streamGeneration=$nextFrameStateGeneration " +
                "previousFrameId=${previousFrameState.frameId ?: -1L} " +
                "previousHasLiveFrame=${previousFrameState.hasLiveFrame} " +
                "connectionGeneration=$connectionGeneration",
        )
        if (reason == "connect") {
            Log.i(TAG, "XR BACKLOG RESET startup streamGeneration=$nextFrameStateGeneration")
        }
    }

    private fun invalidateDisconnectedSession() {
        connectionGeneration += 1L
        activeSocket = null
        binaryDrainRunning.set(false)
        resetFrameState(reason = "invalidate_disconnected_session")
    }

    private fun openSocket(
        endpoint: JetsonEndpoint,
        generation: Long,
        reason: String,
        resetStreamState: Boolean,
    ) {
        cancelFirstFrameActivationWatchdog()
        cancelPendingControlDebounce()
        noteAppInitiatedSocketCancel(
            generation = connectionGeneration,
            reason = reason,
        )
        connectionGeneration = generation
        closeActiveSocket()
        if (resetStreamState) {
            resetFrameState(reason = reason)
        } else {
            activeSocket = null
            binaryDrainRunning.set(false)
        }
        Log.i(TAG, "Connecting to ${endpoint.toWebSocketUrl()} reason=$reason")
        startWebSocketTraceSession(
            endpoint = endpoint,
            generation = generation,
        )
        _snapshot.value = if (resetStreamState) {
            JetsonStreamSnapshot(
                endpoint = endpoint,
                lifecycle = JetsonLifecycle.Connecting,
                lifecycleText = "Connecting to Jetson",
                statusText = endpoint.toWebSocketUrl(),
                connected = false,
                sourceHealthText = "Connecting",
            )
        } else {
            _snapshot.value.copy(
                endpoint = endpoint,
                connected = false,
                lifecycle = JetsonLifecycle.Connecting,
                lifecycleText = "Reconnecting",
                statusText = "Reconnecting...",
                sourceHealthText = "Reconnecting",
                lastError = null,
            )
        }
        activeSocket = okHttpClient.newWebSocket(
            Request.Builder()
                .url(endpoint.toWebSocketUrl())
                .build(),
            createListener(endpoint, generation),
        )
    }

    private fun scheduleSocketReconnect(
        endpoint: JetsonEndpoint,
        generation: Long,
        reason: String,
        delayMs: Long = SOCKET_RECONNECT_DELAY_MS,
    ) {
        cancelPendingZombieSessionReconnect()
        val reconnectGeneration = generation
        pendingZombieSessionReconnectJob = scope.launch {
            delay(delayMs)
            if (reconnectGeneration != connectionGeneration) {
                return@launch
            }
            pendingZombieSessionReconnectJob = null
            Log.i(
                TAG,
                "Reconnecting live stream in place: reason=$reason delayMs=$delayMs endpoint=${endpoint.toWebSocketUrl()}",
            )
            openSocket(
                endpoint = endpoint,
                generation = reconnectGeneration,
                reason = "socket_reconnect:$reason",
                resetStreamState = false,
            )
        }
    }

    private fun markStreamReconnecting(
        endpoint: JetsonEndpoint,
        generation: Long,
        lifecycleText: String,
        statusText: String,
        sourceHealthText: String,
        lastError: String?,
    ) {
        cancelFirstFrameActivationWatchdog()
        activeSocket = null
        binaryDrainRunning.set(false)
        _snapshot.update { current ->
            current.copy(
                endpoint = endpoint,
                connected = false,
                lifecycle = JetsonLifecycle.Connecting,
                lifecycleText = lifecycleText,
                statusText = statusText,
                sourceHealthText = sourceHealthText,
                lastError = lastError,
            )
        }
        scheduleSocketReconnect(
            endpoint = endpoint,
            generation = generation,
            reason = lifecycleText,
        )
    }

    private fun markStreamUnavailable(
        lifecycle: JetsonLifecycle,
        lifecycleText: String,
        statusText: String,
        sourceHealthText: String,
        lastError: String?,
        lastMessageType: String? = null,
        lastMessageSizeBytes: Int? = null,
        invalidateSession: Boolean = false,
    ) {
        cancelFirstFrameActivationWatchdog()
        if (invalidateSession) {
            invalidateDisconnectedSession()
        } else {
            resetFrameState(reason = "mark_stream_unavailable:$lifecycle")
        }
        _snapshot.update { current ->
            current.copy(
                connected = false,
                lifecycle = lifecycle,
                lifecycleText = lifecycleText,
                statusText = statusText,
                sourceHealthText = sourceHealthText,
                lastMessageType = lastMessageType ?: current.lastMessageType,
                lastMessageSizeBytes = lastMessageSizeBytes ?: current.lastMessageSizeBytes,
                hasLiveFrame = false,
                lastError = lastError,
            )
        }
    }

    private fun createListener(
        endpoint: JetsonEndpoint,
        generation: Long,
    ): WebSocketListener {
        return object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                val openedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
                noteWebSocketOpened(
                    endpoint = endpoint,
                    generation = generation,
                    openedAtElapsedNanos = openedAtElapsedNanos,
                )
                val stale = isStale(generation)
                if (stale) {
                    logWebSocketTraceEvent(
                        generation = generation,
                        event = "socket_open_ignored_stale",
                        atElapsedNanos = openedAtElapsedNanos,
                        details = "url=${endpoint.toWebSocketUrl()}",
                    )
                    return
                }
                Log.i(
                    TAG,
                    "WebSocket opened for ${endpoint.toWebSocketUrl()} " +
                        "generation=$generation socketId=${System.identityHashCode(webSocket)}",
                )
                Log.i(
                    TAG,
                    "SOCKET OPEN: ${System.identityHashCode(webSocket)} generation=$generation",
                )
                _snapshot.update {
                    it.copy(
                        endpoint = endpoint,
                        connected = true,
                        lifecycle = JetsonLifecycle.WebSocketOpen,
                        lifecycleText = "WebSocket open",
                        statusText = "Awaiting first frame",
                        sourceHealthText = "Awaiting stream",
                        lastError = null,
                    )
                }
                flushDesiredControlStateForCurrentConnection(reason = "socket_open_sync")
                startFirstFrameActivationWatchdog(
                    endpoint = endpoint,
                    generation = generation,
                )
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val receivedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
                val stale = isStale(generation)
                traceIncomingTextMessage(
                    generation = generation,
                    message = text,
                    receivedAtElapsedNanos = receivedAtElapsedNanos,
                    stale = stale,
                )
                if (stale) {
                    return
                }
                val androidReceiveWallClockMs = System.currentTimeMillis()
                handleTextMessage(
                    message = text,
                    endpoint = endpoint,
                    generation = generation,
                    receivedAtElapsedNanos = receivedAtElapsedNanos,
                    androidReceiveWallClockMs = androidReceiveWallClockMs,
                )
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                val receivedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
                val stale = isStale(generation)
                noteFirstBinaryReceipt(
                    generation = generation,
                    receivedAtElapsedNanos = receivedAtElapsedNanos,
                    byteCount = bytes.size,
                    stale = stale,
                )
                if (stale) {
                    return
                }
                val androidReceiveWallClockMs = System.currentTimeMillis()
                queueLatestBinaryFrame(
                    frameBytes = bytes.toByteArray(),
                    generation = generation,
                    receivedAtElapsedNanos = receivedAtElapsedNanos,
                    androidReceiveWallClockMs = androidReceiveWallClockMs,
                )
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                val closingAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
                val stale = isStale(generation)
                logWebSocketTraceEvent(
                    generation = generation,
                    event = "socket_on_closing",
                    atElapsedNanos = closingAtElapsedNanos,
                    details = "stale=$stale code=$code reason=${reason.toTraceValue()}",
                )
                if (stale) {
                    return
                }
                Log.i(
                    TAG,
                    "WebSocket closing: code=$code reason=$reason " +
                        "generation=$generation socketId=${System.identityHashCode(webSocket)}",
                )
                markStreamReconnecting(
                    endpoint = endpoint,
                    generation = generation,
                    lifecycleText = "Reconnecting",
                    statusText = reason.ifBlank { "Reconnecting..." },
                    sourceHealthText = "Reconnecting",
                    lastError = null,
                )
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                val closedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
                val stale = isStale(generation)
                logWebSocketTraceEvent(
                    generation = generation,
                    event = "socket_on_closed",
                    atElapsedNanos = closedAtElapsedNanos,
                    details = "stale=$stale code=$code reason=${reason.toTraceValue()}",
                )
                if (stale) {
                    return
                }
                Log.i(
                    TAG,
                    "WebSocket closed: code=$code reason=$reason " +
                        "generation=$generation socketId=${System.identityHashCode(webSocket)}",
                )
                markStreamReconnecting(
                    endpoint = endpoint,
                    generation = generation,
                    lifecycleText = "Reconnecting",
                    statusText = reason.ifBlank { "Reconnecting..." },
                    sourceHealthText = "Reconnecting",
                    lastError = null,
                )
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                val failedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
                val stale = isStale(generation)
                logWebSocketTraceEvent(
                    generation = generation,
                    event = "socket_on_failure",
                    atElapsedNanos = failedAtElapsedNanos,
                    details = "stale=$stale responseCode=${response?.code ?: -1} error=${t.toTraceValue()}",
                )
                if (stale) {
                    return
                }
                Log.e(
                    TAG,
                    "WebSocket failure generation=$generation socketId=${System.identityHashCode(webSocket)}",
                    t,
                )
                markStreamReconnecting(
                    endpoint = endpoint,
                    generation = generation,
                    lifecycleText = "Reconnecting",
                    statusText = "Reconnecting...",
                    sourceHealthText = "Connection lost",
                    lastError = t.message ?: "Unknown WebSocket failure.",
                )
            }
        }
    }

    private fun handleTextMessage(
        message: String,
        endpoint: JetsonEndpoint,
        generation: Long,
        receivedAtElapsedNanos: Long,
        androidReceiveWallClockMs: Long,
    ) {
        val messageSizeBytes = message.toByteArray().size
        try {
            val envelope = JSONObject(message)
            val messageType = envelope.optString("messageType")
            val payload = envelope.optJSONObject("payload") ?: JSONObject()

            when (messageType) {
                "capabilities" -> {
                    val senderName = payload.optString("senderName").takeIf(String::isNotBlank)
                    if (senderName != null) {
                        Log.i(TAG, "Capabilities received from $senderName")
                    }
                    _snapshot.update {
                        it.copy(
                            senderName = senderName,
                            lastMessageType = "capabilities",
                            lastMessageSizeBytes = messageSizeBytes,
                            statusText = "Jetson capabilities received.",
                        )
                    }
                    maybeRecoverZombieSession(
                        endpoint = endpoint,
                        generation = generation,
                        messageType = messageType,
                        payload = payload,
                    )
                }

                "transport_status" -> {
                    val transportState = payload.optString("transportState")
                    val parseErrorText = payload.optString("parseErrorText").takeIf(String::isNotBlank)
                    val reportedError = payload.optString("lastError").takeIf(String::isNotBlank)
                    val connected = if (payload.has("connected")) {
                        payload.optBoolean("connected")
                    } else {
                        _snapshot.value.connected
                    }
                    val isReconnecting = transportState.equals("reconnecting", ignoreCase = true)
                    if (isReconnecting || !connected) {
                        markStreamUnavailable(
                            lifecycle = if (isReconnecting) {
                                JetsonLifecycle.Connecting
                            } else {
                                JetsonLifecycle.Disconnected
                            },
                            lifecycleText = if (isReconnecting) {
                                "Retry scheduled"
                            } else {
                                "Disconnected"
                            },
                            statusText = payload.optString("statusText")
                                .takeIf(String::isNotBlank)
                                ?: if (isReconnecting) {
                                    "Transport retry scheduled."
                                } else {
                                    "Transport reported the stream as disconnected."
                                },
                            sourceHealthText = if (isReconnecting) {
                                "Reconnecting"
                            } else {
                                "Disconnected"
                            },
                            lastError = parseErrorText ?: reportedError,
                            lastMessageType = "transport_status",
                            lastMessageSizeBytes = messageSizeBytes,
                            invalidateSession = false,
                        )
                        return
                    }
                    val lifecycleText = if (_snapshot.value.hasLiveFrame) {
                        "Receiving stereo_frame"
                    } else {
                        "Awaiting first frame"
                    }
                    _snapshot.update {
                        it.copy(
                            connected = connected,
                            lifecycle = when (lifecycleText) {
                                "Retry scheduled" -> JetsonLifecycle.Connecting
                                "Receiving stereo_frame" -> JetsonLifecycle.ReceivingStereoFrame
                                "Awaiting first frame" -> JetsonLifecycle.AwaitingFirstFrame
                                else -> JetsonLifecycle.WebSocketOpen
                            },
                            lifecycleText = lifecycleText,
                            statusText = payload.optString("statusText")
                                .takeIf(String::isNotBlank)
                                ?: "Transport update received.",
                            lastMessageType = "transport_status",
                            lastMessageSizeBytes = messageSizeBytes,
                            lastError = parseErrorText ?: reportedError,
                        )
                    }
                    maybeRecoverZombieSession(
                        endpoint = endpoint,
                        generation = generation,
                        messageType = messageType,
                        payload = payload,
                    )
                }

                "source_status" -> {
                    val cameraTelemetry = payload.optJSONObject("cameraTelemetry")
                    val degradedPreview = detectDegradedPreviewTelemetry(
                        cameraTelemetry = cameraTelemetry,
                        statusText = payload.optStringOrNull("statusText"),
                        lastError = payload.optStringOrNull("lastError"),
                    )
                    val sourceHealth = cameraTelemetry
                        ?.optString("captureHealthState")
                        ?.takeIf(String::isNotBlank)
                        ?: payload.optString("sourceState").takeIf(String::isNotBlank)
                        ?: "running"
                    val previousSnapshot = _snapshot.value
                    _snapshot.update {
                        val nextPreviewStereoHealthy =
                            degradedPreview.previewStereoHealthy ?: it.previewStereoHealthy
                        val nextMonocularFallbackActive =
                            it.monocularFallbackActive || degradedPreview.monocularFallbackActive
                        val nextMonocularFallbackReason =
                            degradedPreview.monocularFallbackReason ?: it.monocularFallbackReason
                        val currentSourceHealthText = if (it.connected || it.hasLiveFrame) {
                            when {
                                nextMonocularFallbackActive -> "Monocular fallback"
                                nextPreviewStereoHealthy == false -> "Stereo degraded"
                                else -> humanizeToken(sourceHealth)
                            }
                        } else {
                            it.sourceHealthText
                        }
                        val advertisedStatusText = payload.optString("statusText")
                            .takeIf(String::isNotBlank)
                        it.copy(
                            sourceHealthText = currentSourceHealthText,
                            statusText = when {
                                nextMonocularFallbackActive -> advertisedStatusText
                                    ?.takeIf { it.indicatesMonocularFallback() }
                                    ?: buildMonocularFallbackStatusText(nextMonocularFallbackReason)
                                nextPreviewStereoHealthy == false && it.hasLiveFrame -> advertisedStatusText
                                    ?.takeIf { it.indicatesStereoDegraded() }
                                    ?: "Degraded stereo live view flowing."
                                else -> advertisedStatusText ?: it.statusText
                            },
                            lastMessageType = "source_status",
                            lastMessageSizeBytes = messageSizeBytes,
                            previewStereoHealthy = nextPreviewStereoHealthy,
                            previewSourceEye = degradedPreview.previewSourceEye ?: it.previewSourceEye,
                            monocularFallbackActive = nextMonocularFallbackActive,
                            monocularFallbackReason = nextMonocularFallbackReason,
                        )
                    }
                    if (!previousSnapshot.monocularFallbackActive && degradedPreview.monocularFallbackActive) {
                        Log.i(
                            TAG,
                            "Monocular fallback telemetry detected: " +
                                "reason=${degradedPreview.monocularFallbackReason.toTraceValue()} " +
                                "sourceEye=${degradedPreview.previewSourceEye.toTraceValue()} " +
                                "missingEye=${degradedPreview.previewMissingEye.toTraceValue()} " +
                                "duplicateSourceEye=${degradedPreview.previewDuplicateSourceEye.toTraceValue()} " +
                                "modeHint=${degradedPreview.previewMonocularModeHint.toTraceValue()} " +
                                "displayModeHint=${degradedPreview.previewMonocularDisplayModeHint.toTraceValue()} " +
                                "previewStereoHealthy=${degradedPreview.previewStereoHealthy}",
                        )
                        if (
                            degradedPreview.previewSourceEye != null &&
                            !degradedPreview.previewSourceEye.equals("right", ignoreCase = true)
                        ) {
                            Log.w(
                                TAG,
                                "Monocular fallback source eye is ${degradedPreview.previewSourceEye}; " +
                                    "current product configuration expects right-eye source.",
                            )
                        }
                    } else if (
                        previousSnapshot.previewStereoHealthy != false &&
                        degradedPreview.previewStereoHealthy == false &&
                        !degradedPreview.monocularFallbackActive
                    ) {
                        Log.i(
                            TAG,
                            "Preview stereo telemetry reported degraded stereo; live frames remain eligible.",
                        )
                    }
                    maybeRecoverZombieSession(
                        endpoint = endpoint,
                        generation = generation,
                        messageType = messageType,
                        payload = payload,
                    )
                }

                "error" -> {
                    _snapshot.update {
                        it.copy(
                            lifecycle = JetsonLifecycle.Error,
                            lifecycleText = "Protocol error",
                            statusText = "The stream reported an error.",
                            lastMessageType = "error",
                            lastMessageSizeBytes = messageSizeBytes,
                            lastError = payload.optString("message")
                                .takeIf(String::isNotBlank)
                                ?: "Unknown sender error.",
                        )
                    }
                    maybeRecoverZombieSession(
                        endpoint = endpoint,
                        generation = generation,
                        messageType = messageType,
                        payload = payload,
                    )
                }

                "stereo_frame" -> {
                    scope.launch(decodeDispatcher) {
                        try {
                            val decodeStartedNanos = SystemClock.elapsedRealtimeNanos()
                            val decodedFrame = jsonStereoFrameDecoder.decode(
                                messageText = message,
                                receivedAtElapsedNanos = receivedAtElapsedNanos,
                                androidReceiveWallClockMs = androidReceiveWallClockMs,
                            )
                            publishFrame(
                                frame = decodedFrame,
                                generation = generation,
                                decodeFinishedNanos = SystemClock.elapsedRealtimeNanos(),
                                decodeStartedNanos = decodeStartedNanos,
                                preDecodeQueueWaitNanos = null,
                                decodeIdleGapNanos = null,
                            )
                        } catch (error: Throwable) {
                            publishDecodeFailure(error)
                        }
                    }
                }

                else -> {
                    _snapshot.update {
                        it.copy(
                            lastMessageType = messageType.ifBlank { "unknown" },
                            lastMessageSizeBytes = messageSizeBytes,
                        )
                    }
                }
            }
        } catch (error: Throwable) {
            publishDecodeFailure(error)
        }
    }

    private fun queueLatestBinaryFrame(
        frameBytes: ByteArray,
        generation: Long,
        receivedAtElapsedNanos: Long,
        androidReceiveWallClockMs: Long,
    ) {
        val frameMetadata = try {
            binaryFrameDecoder.peekFrameMetadata(frameBytes)
        } catch (error: Throwable) {
            publishDecodeFailure(error)
            return
        }
        val staleFrameAgeMs = resolveFrameStalenessMs(
            senderSocketSendAtMs = frameMetadata.senderSocketSendAtMs,
            previewReceivedMs = frameMetadata.previewReceivedMs,
            capturePtsMs = frameMetadata.capturePtsMs,
            androidWallClockMs = androidReceiveWallClockMs,
        )
        if (staleFrameAgeMs != null && staleFrameAgeMs > MAX_ACCEPTABLE_FRAME_STALENESS_MS) {
            if (shouldLogFrameTrace(frameMetadata.frameId)) {
                Log.w(
                    TAG,
                    "XR FRAME STALE advisory_pre_decode frameId=${frameMetadata.frameId} " +
                        "stalenessMs=$staleFrameAgeMs action=keep",
                )
            }
        }
        binaryFrameReceiveCount.incrementAndGet()
        lastBinaryEnqueueFps = binaryEnqueueRateMeter.mark(nowMs = receivedAtElapsedNanos / 1_000_000L)
        val enqueueSequence = binaryEnqueueSequence.incrementAndGet()
        var droppedPendingFrame: QueuedBinaryFrame? = null
        synchronized(bufferedBinaryFramesLock) {
            val bufferWasEmpty = bufferedBinaryFrames.isEmpty()
            if (bufferedBinaryFrames.isNotEmpty()) {
                droppedPendingFrame = bufferedBinaryFrames.removeLast()
                val additionallyBufferedFrames = bufferedBinaryFrames.size.toLong()
                bufferedBinaryFrames.clear()
                queuedFrameDropCount.addAndGet(1L + additionallyBufferedFrames)
                overwriteDropCount.addAndGet(1L + additionallyBufferedFrames)
                lastQueueDropStage.set(QueueDropStage.PreDecodeSupersededByNewerFrame)
            }
            bufferedBinaryFrames.addLast(
                QueuedBinaryFrame(
                    bytes = frameBytes,
                    receivedAtElapsedNanos = receivedAtElapsedNanos,
                    androidReceiveWallClockMs = androidReceiveWallClockMs,
                    generation = generation,
                    frameId = frameMetadata.frameId,
                    senderSocketSendAtMs = frameMetadata.senderSocketSendAtMs,
                    previewReceivedMs = frameMetadata.previewReceivedMs,
                    capturePtsMs = frameMetadata.capturePtsMs,
                    enqueueSequence = enqueueSequence,
                ),
            )
            if (bufferWasEmpty && !binaryDrainRunning.get()) {
                bufferNonEmptyWhileDecodeIdleSinceNanos.set(receivedAtElapsedNanos)
            }
            recordBufferedFrameCountSampleLocked()
        }
        droppedPendingFrame?.let { pendingFrame ->
            if (shouldLogFrameTrace(pendingFrame.frameId)) {
                Log.i(
                    TAG,
                    "XR FRAME DROP stale_before_decode frameId=${pendingFrame.frameId} " +
                        "replacementFrameId=${frameMetadata.frameId}",
                )
            }
        }
        if (!binaryDrainRunning.compareAndSet(false, true)) {
            return
        }
        startBinaryDrain(generation)
    }

    private fun maybeLogFirstQueueDrop(
        stage: QueueDropStage,
        details: String,
    ) {
        if (!firstQueueDropLogged.compareAndSet(false, true)) {
            return
        }
        Log.i(
            TAG,
            "First queueDrop occurred at ${stage.diagnosticsLabel} before bitmap handoff: $details",
        )
    }

    private fun startBinaryDrain(generation: Long) {
        scope.launch(decodeDispatcher) {
            try {
                while (true) {
                    if (isStale(generation)) {
                        break
                    }
                    val nextFrame = pollBufferedBinaryFrame() ?: break
                    if (isStale(nextFrame.generation)) {
                        continue
                    }
                    val decodeStartedNanos = SystemClock.elapsedRealtimeNanos()
                    lastBinaryDecodeFps = binaryDecodeRateMeter.mark(nowMs = decodeStartedNanos / 1_000_000L)
                    binaryFrameDecodeStartCount.incrementAndGet()
                    val decodeIdleGapNanos = recordDecodeIdleGapIfNeeded(decodeStartedNanos)
                    val queueWaitNanos = (decodeStartedNanos - nextFrame.receivedAtElapsedNanos).coerceAtLeast(0L)
                    recordDurationSample(
                        lastValue = lastBinaryQueueWaitNanos,
                        totalValue = totalBinaryQueueWaitNanos,
                        maxValue = maxBinaryQueueWaitNanos,
                        durationNanos = queueWaitNanos,
                    )
                    noteFirstBinaryDecodeAttempt(
                        generation = generation,
                        decodeStartedAtElapsedNanos = decodeStartedNanos,
                        byteCount = nextFrame.bytes.size,
                        queueWaitNanos = queueWaitNanos,
                    )
                    val decodedFrame = try {
                        binaryFrameDecoder.decode(
                            messageBytes = nextFrame.bytes,
                            receivedAtElapsedNanos = nextFrame.receivedAtElapsedNanos,
                            androidReceiveWallClockMs = nextFrame.androidReceiveWallClockMs,
                        )
                    } catch (error: Throwable) {
                        noteFirstBinaryDecodeFailure(
                            generation = generation,
                            decodeFailedAtElapsedNanos = SystemClock.elapsedRealtimeNanos(),
                            byteCount = nextFrame.bytes.size,
                            error = error,
                        )
                        throw error
                    }
                    if (hasBufferedBinaryFrameNewerThan(nextFrame.enqueueSequence)) {
                        queuedFrameDropCount.incrementAndGet()
                        if (shouldLogFrameTrace(nextFrame.frameId)) {
                            Log.i(
                                TAG,
                                "XR FRAME DROP superseded_during_decode frameId=${nextFrame.frameId}",
                            )
                        }
                        continue
                    }
                    val decodedFrameStalenessMs = resolveFrameStalenessMs(
                        senderSocketSendAtMs = decodedFrame.senderSocketSendAtMs,
                        previewReceivedMs = decodedFrame.previewReceivedMs,
                        capturePtsMs = decodedFrame.capturePtsMs,
                        androidWallClockMs = System.currentTimeMillis(),
                    )
                    if (
                        decodedFrameStalenessMs != null &&
                        decodedFrameStalenessMs > MAX_ACCEPTABLE_FRAME_STALENESS_MS
                    ) {
                        if (shouldLogFrameTrace(decodedFrame.frameId)) {
                            Log.w(
                                TAG,
                                "XR FRAME STALE advisory_post_decode frameId=${decodedFrame.frameId} " +
                                    "stalenessMs=$decodedFrameStalenessMs action=keep",
                            )
                        }
                    }
                    noteFirstBinaryDecodeSuccess(
                        generation = generation,
                        decodeFinishedAtElapsedNanos = SystemClock.elapsedRealtimeNanos(),
                        frameId = decodedFrame.frameId,
                        byteCount = decodedFrame.messageSizeBytes,
                    )
                    publishFrame(
                        frame = decodedFrame,
                        generation = generation,
                        decodeFinishedNanos = SystemClock.elapsedRealtimeNanos(),
                        decodeStartedNanos = decodeStartedNanos,
                        preDecodeQueueWaitNanos = queueWaitNanos,
                        decodeIdleGapNanos = decodeIdleGapNanos,
                    )
                }
            } catch (error: Throwable) {
                publishDecodeFailure(error)
            } finally {
                binaryDrainRunning.set(false)
                if (
                    !isStale(generation) &&
                    hasBufferedBinaryFrames() &&
                    binaryDrainRunning.compareAndSet(false, true)
                ) {
                    startBinaryDrain(generation)
                }
            }
        }
    }

    private fun publishFrame(
        frame: DecodedJetsonStereoFrame,
        generation: Long,
        decodeFinishedNanos: Long,
        decodeStartedNanos: Long,
        preDecodeQueueWaitNanos: Long?,
        decodeIdleGapNanos: Long?,
    ) {
        if (isStale(generation)) {
            if (frame.frameId % PERFORMANCE_LOG_INTERVAL_FRAMES == 0L) {
                Log.i(
                    TAG,
                    "XR FRAME SKIPPED reason=stale_generation frameId=${frame.frameId} generation=$generation",
                )
            }
            return
        }
        val previousSnapshot = _snapshot.value
        val previousFrameState = _frameState.value
        val latestPublishedFrameId = lastPublishedFrameId.get()
        val latestPublishedReceivedAtElapsedNanos = previousFrameState.receivedAtElapsedNanos
        if (
            latestPublishedReceivedAtElapsedNanos != null &&
            frame.receivedAtElapsedNanos <= latestPublishedReceivedAtElapsedNanos
        ) {
            Log.i(
                TAG,
                "XR FRAME DROP stale_publish_order frameId=${frame.frameId} " +
                    "receivedAtElapsedNanos=${frame.receivedAtElapsedNanos} " +
                    "latestPublishedReceivedAtElapsedNanos=$latestPublishedReceivedAtElapsedNanos " +
                    "latestPublishedFrameId=$latestPublishedFrameId",
            )
            return
        }
        val nonMonotonicFrameId = latestPublishedFrameId >= 0L && frame.frameId <= latestPublishedFrameId
        val firstLiveFrame = !previousSnapshot.hasLiveFrame
        val currentFrameStateGeneration = frameStateGeneration.get()
        val receiveFps = receiveRateMeter.mark()
        updateDroppedFrameCount(frame.frameId)
        val independentEyeBitmaps = frame.leftBitmap !== frame.rightBitmap
        val mirroredEyesDetected = frame.mirroredEyesDetected
        val inferredMonocularFallbackActive =
            previousSnapshot.monocularFallbackActive || mirroredEyesDetected
        val inferredMonocularFallbackReason = previousSnapshot.monocularFallbackReason
            ?: if (mirroredEyesDetected) {
                "Jetson mirrored one live camera into both eye payloads."
            } else {
                null
            }
        val inferredPreviewStereoHealthy = when {
            mirroredEyesDetected -> false
            else -> previousSnapshot.previewStereoHealthy
        }
        val publishCount = binaryFramePublishCount.incrementAndGet()
        val shouldLogFrameTrace = firstLiveFrame ||
            publishCount % PERFORMANCE_LOG_INTERVAL_FRAMES == 0L ||
            nonMonotonicFrameId

        val publishWorkStartedNanos = SystemClock.elapsedRealtimeNanos()
        val decodeTimeMs = nanosToMilliseconds(decodeFinishedNanos - decodeStartedNanos)
        val frameStatePublishedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
        val presentPathUiSnapshot = presentPathMetrics.uiSnapshot()
        recordDurationSample(
            lastValue = lastDecodeToFrameStatePublishNanos,
            totalValue = totalDecodeToFrameStatePublishNanos,
            maxValue = maxDecodeToFrameStatePublishNanos,
            durationNanos = (frameStatePublishedAtElapsedNanos - decodeFinishedNanos).coerceAtLeast(0L),
        )
        decodeToFrameStatePublishSampleCount.incrementAndGet()
        val nextFrameState = StereoRenderableFrame(
            streamGeneration = currentFrameStateGeneration,
            frameId = frame.frameId,
            timestampMs = frame.timestampMs,
            capturePtsMs = frame.capturePtsMs,
            previewReceivedMs = frame.previewReceivedMs,
            senderSocketSendAtMs = frame.senderSocketSendAtMs,
            androidReceiveWallClockMs = frame.androidReceiveWallClockMs,
            leftBitmap = frame.leftBitmap,
            rightBitmap = frame.rightBitmap,
            messageSizeBytes = frame.messageSizeBytes,
            receivedAtElapsedNanos = frame.receivedAtElapsedNanos,
            receiveFps = receiveFps,
            decodeTimeMs = decodeTimeMs.takeIf { instrumentationEnabled.get() },
            bitmapUpdateTimeMs = previousFrameState.bitmapUpdateTimeMs.takeIf { instrumentationEnabled.get() },
            bitmapReuseStats = frame.bitmapReuseStats,
            presentationFps = presentPathUiSnapshot.presentationFps.takeIf { instrumentationEnabled.get() },
            presentationLatencyMs = presentPathUiSnapshot.presentationLatencyMs
                .takeIf { instrumentationEnabled.get() },
            receiveToPresentationLatencyMs = presentPathUiSnapshot.receiveToPresentationLatencyMs
                .takeIf { instrumentationEnabled.get() },
            droppedFrameCount = droppedFrameCount.get().toInt(),
            queuedFrameDropCount = queuedFrameDropCount.get().toInt(),
            presentationLagFrameCount = currentPresentationLag(frame.frameId),
            decodedAtElapsedNanos = decodeFinishedNanos,
            frameStatePublishedAtElapsedNanos = frameStatePublishedAtElapsedNanos,
            preDecodeQueueWaitNanos = preDecodeQueueWaitNanos,
            decodeIdleGapNanos = decodeIdleGapNanos,
            thermalHotspots = frame.thermalHotspots,
            layoutHint = frame.layoutHint,
        )
        if (nonMonotonicFrameId && shouldLogFrameTrace) {
            Log.w(
                TAG,
                "XR FRAME PUBLISH non_monotonic_frame_id action=keep frameId=${frame.frameId} " +
                    "latestPublishedFrameId=$latestPublishedFrameId " +
                    "receivedAtElapsedNanos=${frame.receivedAtElapsedNanos} " +
                    "latestPublishedReceivedAtElapsedNanos=${latestPublishedReceivedAtElapsedNanos ?: -1L} " +
                    "publishCount=$publishCount",
            )
        }
        if (shouldLogFrameTrace) {
            Log.i(
                TAG,
                "XR FRAME PUBLISH frameId=${frame.frameId} generation=$generation " +
                    "streamGeneration=$currentFrameStateGeneration hasLiveFrame=${nextFrameState.hasLiveFrame} " +
                    "publishCount=$publishCount",
            )
        }

        val frameStatePublishStartedNanos = frameStatePublishedAtElapsedNanos
        _frameState.value = nextFrameState
        val frameStatePublishNanos = SystemClock.elapsedRealtimeNanos() - frameStatePublishStartedNanos
        recordDurationSample(
            lastValue = lastFrameStatePublishNanos,
            totalValue = totalFrameStatePublishNanos,
            maxValue = maxFrameStatePublishNanos,
            durationNanos = frameStatePublishNanos,
        )
        val bitmapUpdateTimeMs = nanosToMilliseconds(frameStatePublishNanos)

        if (instrumentationEnabled.get()) {
            _frameState.update { current ->
                if (current.frameId != frame.frameId) {
                    current
                } else {
                    current.copy(bitmapUpdateTimeMs = bitmapUpdateTimeMs)
                }
            }
        }

        if (firstLiveFrame) {
            cancelFirstFrameActivationWatchdog()
            cancelPendingZombieSessionReconnect()
            val snapshotUpdateStartedNanos = SystemClock.elapsedRealtimeNanos()
            _snapshot.update { current ->
                current.copy(
                    connected = true,
                    lifecycle = JetsonLifecycle.ReceivingStereoFrame,
                    lifecycleText = "Receiving stereo_frame",
                    statusText = when {
                        inferredMonocularFallbackActive -> current.statusText
                            .takeIf { it.indicatesMonocularFallback() }
                            ?: buildMonocularFallbackStatusText(inferredMonocularFallbackReason)
                        inferredPreviewStereoHealthy == false -> current.statusText
                            .takeIf { it.indicatesStereoDegraded() }
                            ?: "Degraded stereo live view flowing."
                        else -> "Live stereo imagery flowing."
                    },
                    sourceHealthText = when {
                        inferredMonocularFallbackActive -> "Monocular fallback"
                        inferredPreviewStereoHealthy == false -> "Stereo degraded"
                        current.sourceHealthText.shouldYieldHealthyOnFirstLiveFrame() -> "Healthy"
                        else -> current.sourceHealthText
                    },
                    lastMessageType = "stereo_frame",
                    lastMessageSizeBytes = frame.messageSizeBytes,
                    hasLiveFrame = true,
                    lastError = null,
                    previewStereoHealthy = inferredPreviewStereoHealthy,
                    monocularFallbackActive = inferredMonocularFallbackActive,
                    monocularFallbackReason = inferredMonocularFallbackReason,
                )
            }
            recordDurationSample(
                lastValue = lastSnapshotUpdateNanos,
                totalValue = totalSnapshotUpdateNanos,
                maxValue = maxSnapshotUpdateNanos,
                durationNanos = SystemClock.elapsedRealtimeNanos() - snapshotUpdateStartedNanos,
            )
        } else if (mirroredEyesDetected && !previousSnapshot.monocularFallbackActive) {
            _snapshot.update { current ->
                current.copy(
                    statusText = current.statusText
                        .takeIf { it.indicatesMonocularFallback() }
                        ?: buildMonocularFallbackStatusText(inferredMonocularFallbackReason),
                    sourceHealthText = "Monocular fallback",
                    previewStereoHealthy = false,
                    monocularFallbackActive = true,
                    monocularFallbackReason = inferredMonocularFallbackReason,
                )
            }
        }

        recordDurationSample(
            lastValue = lastPublishWorkNanos,
            totalValue = totalPublishWorkNanos,
            maxValue = maxPublishWorkNanos,
            durationNanos = SystemClock.elapsedRealtimeNanos() - publishWorkStartedNanos,
        )
        if (shouldLogFrameTrace) {
            Log.i(
                TAG,
                "XR FRAME RECEIVED frameId=${frame.frameId} generation=$generation " +
                    "queueWaitMs=${formatMetric(preDecodeQueueWaitNanos?.let(::nanosToMilliseconds))} " +
                    "receivedAtElapsedNanos=${frame.receivedAtElapsedNanos} " +
                    "publishCount=$publishCount",
            )
            Log.i(
                TAG,
                "XR FRAME DECODED frameId=${frame.frameId} " +
                    "generation=$generation " +
                    "streamGeneration=$currentFrameStateGeneration " +
                    "leftBitmapId=${System.identityHashCode(frame.leftBitmap)} " +
                    "rightBitmapId=${System.identityHashCode(frame.rightBitmap)} " +
                    "mirroredEyes=$mirroredEyesDetected " +
                    "publishCount=$publishCount",
            )
            Log.i(
                TAG,
                "XR FRAME PRESENT newest frameId=${frame.frameId} " +
                    "generation=$generation streamGeneration=$currentFrameStateGeneration " +
                    "publishCount=$publishCount",
            )
        }
        if (mirroredEyesDetected && !previousSnapshot.monocularFallbackActive) {
            Log.i(
                TAG,
                "Monocular fallback inferred from mirrored eye payloads: frameId=${frame.frameId}",
            )
        }
        if (firstLiveFrame) {
            Log.i(
                TAG,
                "First stereo frame rendered: frameId=${frame.frameId}, size=${frame.messageSizeBytes} bytes, " +
                    "streamGeneration=$currentFrameStateGeneration, " +
                    "leftBitmapId=${System.identityHashCode(frame.leftBitmap)}, " +
                    "rightBitmapId=${System.identityHashCode(frame.rightBitmap)}, " +
                    "independentEyes=$independentEyeBitmaps, " +
                    "mirroredEyes=$mirroredEyesDetected",
            )
        } else if (!independentEyeBitmaps) {
            Log.w(TAG, "Stereo frame ${frame.frameId} reused the same Bitmap instance for both eyes.")
        }
        maybeLogPerformanceSample(frame.frameId)
    }

    private fun updateDroppedFrameCount(frameId: Long) {
        val previousFrameId = lastPublishedFrameId.getAndSet(frameId)
        if (previousFrameId >= 0L && frameId > previousFrameId + 1L) {
            droppedFrameCount.addAndGet(frameId - previousFrameId - 1L)
        }
    }

    private fun currentPresentationLag(frameId: Long): Int {
        val presentedFrameId = lastPresentedFrameId.get()
        if (presentedFrameId < 0L || frameId <= presentedFrameId) {
            return 0
        }
        return (frameId - presentedFrameId).coerceAtMost(Int.MAX_VALUE.toLong()).toInt()
    }

    private fun maybeLogPerformanceSample(frameId: Long) {
        val lastLoggedFrameId = lastPerformanceLogFrameId.get()
        val shouldLog = lastLoggedFrameId < 0L || frameId - lastLoggedFrameId >= PERFORMANCE_LOG_INTERVAL_FRAMES
        if (!shouldLog) {
            return
        }
        lastPerformanceLogFrameId.set(frameId)
        val current = _frameState.value
        Log.i(
            TAG,
            "XR perf sample: mode=${currentPresenterExperimentMode.wireValue} frameId=$frameId " +
                "receiveFps=${formatMetric(current.receiveFps)} " +
                "presentationFps=${formatMetric(current.presentationFps)} " +
                "decodeMs=${formatMetric(current.decodeTimeMs)} " +
                "handoffMs=${formatMetric(current.bitmapUpdateTimeMs)} " +
                "decodeToPublishMs=${formatDurationSummary(lastDecodeToFrameStatePublishNanos, totalDecodeToFrameStatePublishNanos, maxDecodeToFrameStatePublishNanos, decodeToFrameStatePublishSampleCount)} " +
                "decodeToPostMs=${formatMetric(current.presentationLatencyMs)} " +
                "receiveToPostMs=${formatMetric(current.receiveToPresentationLatencyMs)} " +
                "sourceAgeMs=${formatMetric(sourceTimestampAgeMs(current.timestampMs))} " +
                "reuse=${formatBitmapReuse(current.bitmapReuseStats)} " +
                "dropped=${current.droppedFrameCount} " +
                "queueDrops=${current.queuedFrameDropCount} " +
                "lagFrames=${current.presentationLagFrameCount} " +
                "dropStage=${lastQueueDropStage.get()?.diagnosticsLabel ?: "none"} " +
                "binaryRates=${formatMetric(lastBinaryEnqueueFps)}/${formatMetric(lastBinaryDecodeFps)} " +
                "binaryFrames=${binaryFrameReceiveCount.get()}/${binaryFrameDecodeStartCount.get()}/${binaryFramePublishCount.get()} " +
                "buffer=${formatBufferSizeSummary()} " +
                "dropReasons=${bufferFullEvictionDropCount.get()}/${overwriteDropCount.get()} " +
                "idleGapMs=${formatDurationSummary(lastDecodeIdleGapNanos, totalDecodeIdleGapNanos, maxDecodeIdleGapNanos, decodeIdleGapSampleCount)} " +
                "queueWaitMs=${formatDurationSummary(lastBinaryQueueWaitNanos, totalBinaryQueueWaitNanos, maxBinaryQueueWaitNanos, binaryFrameDecodeStartCount)} " +
                "frameStateMs=${formatDurationSummary(lastFrameStatePublishNanos, totalFrameStatePublishNanos, maxFrameStatePublishNanos, binaryFramePublishCount)} " +
                "snapshotMs=${formatDurationSummary(lastSnapshotUpdateNanos, totalSnapshotUpdateNanos, maxSnapshotUpdateNanos, binaryFramePublishCount)} " +
                "publishMs=${formatDurationSummary(lastPublishWorkNanos, totalPublishWorkNanos, maxPublishWorkNanos, binaryFramePublishCount)}",
        )
        Log.i(TAG, "XR present mode=${currentPresenterExperimentMode.wireValue} left: ${presentPathMetrics.formatEyeSummary(StereoEye.Left)}")
        Log.i(TAG, "XR present mode=${currentPresenterExperimentMode.wireValue} right: ${presentPathMetrics.formatEyeSummary(StereoEye.Right)}")
        Log.i(TAG, "XR stereo pair mode=${currentPresenterExperimentMode.wireValue}: ${presentPathMetrics.formatStereoPairSummary()}")
    }

    private fun publishDecodeFailure(error: Throwable) {
        Log.e(TAG, "Failed to decode Jetson message", error)
        _snapshot.update {
            it.copy(
                lifecycle = JetsonLifecycle.Error,
                lifecycleText = "Decode failed",
                statusText = "A frame or protocol payload could not be decoded.",
                lastError = error.message ?: "Unknown decode error.",
            )
        }
    }

    private fun isStale(generation: Long): Boolean = generation != connectionGeneration

    private fun startFirstFrameActivationWatchdog(
        endpoint: JetsonEndpoint,
        generation: Long,
    ) {
        cancelFirstFrameActivationWatchdog()
        firstFrameActivationWatchdogJob = scope.launch {
            logStartupWatchdogState(
                generation = generation,
                event = "first_frame_watchdog_armed",
                details = "timeoutMs=$FIRST_FRAME_ACTIVATION_TIMEOUT_MS",
            )
            delay(FIRST_FRAME_ACTIVATION_TIMEOUT_MS)
            if (isStale(generation) || hasFirstBinaryProgress(generation) || _snapshot.value.hasLiveFrame) {
                logStartupWatchdogState(
                    generation = generation,
                    event = "first_frame_watchdog_disarmed",
                    details = "reason=${resolveStartupProgressReason(generation, _snapshot.value.hasLiveFrame)}",
                )
                return@launch
            }
            val startupProgress = resolveHealthyStartupProgress(generation)
            if (startupProgress != null) {
                logHealthyStartupFirstFrameGrace(
                    generation = generation,
                    startupProgress = startupProgress,
                )
                delay(HEALTHY_STARTUP_FIRST_FRAME_GRACE_MS)
                if (isStale(generation) || hasFirstBinaryProgress(generation) || _snapshot.value.hasLiveFrame) {
                    logStartupWatchdogState(
                        generation = generation,
                        event = "first_frame_watchdog_disarmed",
                        details = "reason=${resolveStartupProgressReason(generation, _snapshot.value.hasLiveFrame)}",
                    )
                    return@launch
                }
                Log.w(
                    TAG,
                    "Zombie watchdog warning only: No live stereo frame arrived within 4.0 seconds of WebSocket open after healthy startup grace.",
                )
                return@launch
            }
            Log.w(
                TAG,
                "Zombie watchdog warning only: No live stereo frame arrived within 3.5 seconds of WebSocket open.",
            )
        }
    }

    private fun resolveHealthyStartupProgress(generation: Long): HealthyStartupProgress? {
        val traceSession = synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]
        } ?: return null
        return resolveHealthyStartupProgress(
            transportState = traceSession.firstTransportState,
            sourceState = traceSession.firstSourceState,
            transportStatusText = traceSession.firstTransportStatusText,
            sourceStatusText = traceSession.firstSourceStatusText,
        )
    }

    private fun logHealthyStartupFirstFrameGrace(
        generation: Long,
        startupProgress: HealthyStartupProgress,
    ) {
        val traceSession = synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]
        }
        logWebSocketTraceEvent(
            generation = generation,
            event = "first_frame_timeout_grace",
            atElapsedNanos = SystemClock.elapsedRealtimeNanos(),
            details = "transportState=${traceSession?.firstTransportState.toTraceValue()} " +
                "transportStatus=${traceSession?.firstTransportStatusText.toTraceValue()} " +
                "sourceState=${traceSession?.firstSourceState.toTraceValue()} " +
                "sourceStatus=${traceSession?.firstSourceStatusText.toTraceValue()} " +
                "progress=${startupProgress.reason} " +
                "graceMs=$HEALTHY_STARTUP_FIRST_FRAME_GRACE_MS",
        )
    }

    private fun cancelFirstFrameActivationWatchdog() {
        firstFrameActivationWatchdogJob?.cancel()
        firstFrameActivationWatchdogJob = null
    }

    private fun cancelPendingZombieSessionReconnect() {
        pendingZombieSessionReconnectJob?.cancel()
        pendingZombieSessionReconnectJob = null
    }

    private fun maybeRecoverZombieSession(
        endpoint: JetsonEndpoint,
        generation: Long,
        messageType: String,
        payload: JSONObject,
    ) {
        if (_snapshot.value.hasLiveFrame || hasFirstBinaryProgress(generation)) {
            logStartupWatchdogState(
                generation = generation,
                event = "zombie_recovery_suppressed",
                details = "messageType=$messageType reason=${resolveStartupProgressReason(generation, _snapshot.value.hasLiveFrame)}",
            )
            return
        }
        val signal = detectZombieSessionSignal(
            messageType = messageType,
            payload = payload,
        ) ?: return
        Log.w(
            TAG,
            "Zombie recovery warning only: reason=${signal.reason} messageType=$messageType generation=$generation",
        )
    }

    private fun recoverZombieSession(
        endpoint: JetsonEndpoint,
        generation: Long,
        signal: ZombieSessionSignal,
    ) {
        if (isStale(generation) || _snapshot.value.hasLiveFrame || hasFirstBinaryProgress(generation)) {
            logStartupWatchdogState(
                generation = generation,
                event = "zombie_recovery_disarmed",
                details = "reason=${resolveStartupProgressReason(generation, _snapshot.value.hasLiveFrame)}",
            )
            return
        }
        Log.w(TAG, "Zombie session warning only: ${signal.reason}")
    }

    private fun hasFirstBinaryProgress(generation: Long): Boolean {
        val traceSession = synchronized(webSocketTraceSessionsLock) {
            webSocketTraceSessions[generation]
        } ?: return false
        return traceSession.firstBinaryReceiptAtElapsedNanos != null
    }

    private fun resolveStartupProgressReason(
        generation: Long,
        hasLiveFrame: Boolean,
    ): String {
        if (hasLiveFrame) {
            return "live_frame_available"
        }
        if (hasFirstBinaryProgress(generation)) {
            return "first_binary_received"
        }
        val startupProgress = resolveHealthyStartupProgress(generation)
        return startupProgress?.reason ?: "no_startup_progress"
    }

    private fun logStartupWatchdogState(
        generation: Long,
        event: String,
        details: String,
    ) {
        logWebSocketTraceEvent(
            generation = generation,
            event = event,
            atElapsedNanos = SystemClock.elapsedRealtimeNanos(),
            details = details,
        )
    }

    private fun clearBufferedBinaryFrames() {
        synchronized(bufferedBinaryFramesLock) {
            bufferedBinaryFrames.clear()
            recordBufferedFrameCountSampleLocked()
        }
        bufferNonEmptyWhileDecodeIdleSinceNanos.set(0L)
    }

    private fun hasBufferedBinaryFrameNewerThan(
        enqueueSequence: Long,
    ): Boolean {
        synchronized(bufferedBinaryFramesLock) {
            return bufferedBinaryFrames.lastOrNull()?.enqueueSequence?.let { latestSequence ->
                latestSequence > enqueueSequence
            } ?: false
        }
    }

    private fun pollBufferedBinaryFrame(): QueuedBinaryFrame? {
        synchronized(bufferedBinaryFramesLock) {
            if (bufferedBinaryFrames.isEmpty()) {
                return null
            }
            val nextFrame = if (bufferedBinaryFrames.size == 1) {
                bufferedBinaryFrames.removeFirst()
            } else {
                // If decode falls behind, skip buffered stale frames and decode the freshest frame next.
                val freshestFrame = bufferedBinaryFrames.removeLast()
                val oldestSupersededFrame = bufferedBinaryFrames.first()
                val supersededFrameCount = bufferedBinaryFrames.size.toLong()
                bufferedBinaryFrames.clear()
                queuedFrameDropCount.addAndGet(supersededFrameCount)
                overwriteDropCount.addAndGet(supersededFrameCount)
                lastQueueDropStage.set(QueueDropStage.PreDecodeSupersededByNewerFrame)
                maybeLogFirstQueueDrop(
                    stage = QueueDropStage.PreDecodeSupersededByNewerFrame,
                    details = "supersededFrames=$supersededFrameCount " +
                        "supersededFrameAgeMs=${formatMetric(nanosToMilliseconds((freshestFrame.receivedAtElapsedNanos - oldestSupersededFrame.receivedAtElapsedNanos).coerceAtLeast(0L)))}",
                )
                freshestFrame
            }
            recordBufferedFrameCountSampleLocked()
            return nextFrame
        }
    }

    private fun resolveFrameStalenessMs(
        senderSocketSendAtMs: Long?,
        previewReceivedMs: Long?,
        capturePtsMs: Long?,
        androidWallClockMs: Long,
    ): Long? {
        val freshestKnownWallClockMs = senderSocketSendAtMs ?: previewReceivedMs ?: capturePtsMs
        return freshestKnownWallClockMs?.let { timestampMs ->
            val rawTransportAgeMs = androidWallClockMs - timestampMs
            val baselineTransportAgeMs = minimumObservedFrameTransportAgeMs.updateAndGet { currentMinimum ->
                minOf(currentMinimum, rawTransportAgeMs)
            }
            (rawTransportAgeMs - baselineTransportAgeMs).coerceAtLeast(0L)
        }
    }

    private fun shouldLogFrameTrace(
        frameId: Long,
    ): Boolean {
        return frameId <= 1L || frameId % PERFORMANCE_LOG_INTERVAL_FRAMES == 0L
    }

    private fun hasBufferedBinaryFrames(): Boolean {
        synchronized(bufferedBinaryFramesLock) {
            return bufferedBinaryFrames.isNotEmpty()
        }
    }

    private fun recordBufferedFrameCountSampleLocked() {
        val bufferSize = bufferedBinaryFrames.size.toLong()
        lastBufferedFrameCount.set(bufferSize)
        totalBufferedFrameCount.addAndGet(bufferSize)
        bufferedFrameSampleCount.incrementAndGet()
        updateMaxValue(maxBufferedFrameCount, bufferSize)
    }

    private fun recordDecodeIdleGapIfNeeded(
        decodeStartedNanos: Long,
    ): Long? {
        val idleStartedAtNanos = bufferNonEmptyWhileDecodeIdleSinceNanos.getAndSet(0L)
        if (idleStartedAtNanos <= 0L) {
            return null
        }
        val decodeIdleGapNanos = (decodeStartedNanos - idleStartedAtNanos).coerceAtLeast(0L)
        recordDurationSample(
            lastValue = lastDecodeIdleGapNanos,
            totalValue = totalDecodeIdleGapNanos,
            maxValue = maxDecodeIdleGapNanos,
            durationNanos = decodeIdleGapNanos,
        )
        decodeIdleGapSampleCount.incrementAndGet()
        return decodeIdleGapNanos
    }

    private class PresentPathMetricsTracker {
        private val lock = Any()
        private val eyeMetricsByEye = mutableMapOf(
            StereoEye.Left to EyePresentPathMetrics(),
            StereoEye.Right to EyePresentPathMetrics(),
        )
        private val pendingReceivePairs = LinkedHashMap<Long, StereoPairTiming>()
        private val pendingPresentPairs = LinkedHashMap<Long, StereoPairTiming>()
        private val presenterReceiveSkewStats = RunningDurationStats()
        private val presentSkewStats = RunningDurationStats()

        fun reset() {
            synchronized(lock) {
                eyeMetricsByEye.values.forEach(EyePresentPathMetrics::reset)
                pendingReceivePairs.clear()
                pendingPresentPairs.clear()
                presenterReceiveSkewStats.reset()
                presentSkewStats.reset()
            }
        }

        fun uiSnapshot(): PresentPathUiSnapshot {
            synchronized(lock) {
                val leftMetrics = eyeMetricsByEye.getValue(StereoEye.Left)
                val rightMetrics = eyeMetricsByEye.getValue(StereoEye.Right)
                return PresentPathUiSnapshot(
                    presentationFps = averageFloat(leftMetrics.lastPresentFps, rightMetrics.lastPresentFps),
                    presentationLatencyMs = averageFloat(
                        leftMetrics.decodeToPresentStats.averageMs(),
                        rightMetrics.decodeToPresentStats.averageMs(),
                    ),
                    receiveToPresentationLatencyMs = averageFloat(
                        leftMetrics.receiveToPresentStats.averageMs(),
                        rightMetrics.receiveToPresentStats.averageMs(),
                    ),
                )
            }
        }

        fun currentLagAnchorFrameId(): Long {
            synchronized(lock) {
                val leftPresentedFrameId = eyeMetricsByEye.getValue(StereoEye.Left).lastPresentedFrameId
                val rightPresentedFrameId = eyeMetricsByEye.getValue(StereoEye.Right).lastPresentedFrameId
                return when {
                    leftPresentedFrameId >= 0L && rightPresentedFrameId >= 0L -> {
                        minOf(leftPresentedFrameId, rightPresentedFrameId)
                    }
                    leftPresentedFrameId >= 0L -> leftPresentedFrameId
                    rightPresentedFrameId >= 0L -> rightPresentedFrameId
                    else -> -1L
                }
            }
        }

        fun recordPresenterReceive(event: StereoEyePresenterReceiveEvent) {
            synchronized(lock) {
                val eyeMetrics = eyeMetricsByEye.getValue(event.eye)
                eyeMetrics.receivedCount += 1L
                eyeMetrics.lastReceiveFps = eyeMetrics.receiveRateMeter.mark(
                    nowMs = event.presenterReceivedAtElapsedNanos / 1_000_000L,
                )
                val previousReceivedFrameId = eyeMetrics.lastReceivedFrameId
                if (previousReceivedFrameId >= 0L && event.frameId > previousReceivedFrameId + 1L) {
                    eyeMetrics.receiveGapFrameCount += event.frameId - previousReceivedFrameId - 1L
                }
                eyeMetrics.lastReceivedFrameId = event.frameId
                eyeMetrics.publishToPresenterStats.record(
                    (event.presenterReceivedAtElapsedNanos - event.frameStatePublishedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                if (event.supersededPendingFrame) {
                    eyeMetrics.supersededPendingFrameCount += 1L
                }
                recordStereoPairTiming(
                    pendingPairs = pendingReceivePairs,
                    stats = presenterReceiveSkewStats,
                    frameId = event.frameId,
                    eye = event.eye,
                    timestampNanos = event.presenterReceivedAtElapsedNanos,
                )
            }
        }

        fun recordFramePresented(event: StereoEyeFramePresentedEvent) {
            synchronized(lock) {
                val eyeMetrics = eyeMetricsByEye.getValue(event.eye)
                eyeMetrics.presentCount += 1L
                eyeMetrics.lastPresentFps = eyeMetrics.presentRateMeter.mark(
                    nowMs = event.presentedAtElapsedNanos / 1_000_000L,
                )
                val previousPresentedFrameId = eyeMetrics.lastPresentedFrameId
                if (previousPresentedFrameId >= 0L && event.frameId > previousPresentedFrameId + 1L) {
                    eyeMetrics.presentGapFrameCount += event.frameId - previousPresentedFrameId - 1L
                }
                eyeMetrics.lastPresentedFrameId = event.frameId
                if (eyeMetrics.lastPresentedAtElapsedNanos > 0L) {
                    val presentIntervalNanos = (
                        event.presentedAtElapsedNanos - eyeMetrics.lastPresentedAtElapsedNanos
                    ).coerceAtLeast(0L)
                    eyeMetrics.presentIntervalStats.record(presentIntervalNanos)
                    if (presentIntervalNanos >= PRESENT_STALL_THRESHOLD_NANOS) {
                        eyeMetrics.presentStallCount += 1L
                        if ((event.preDecodeQueueWaitNanos ?: 0L) >= QUEUE_SPIKE_CORRELATION_THRESHOLD_NANOS) {
                            eyeMetrics.presentStallsWithQueueSpike += 1L
                        }
                        if ((event.decodeIdleGapNanos ?: 0L) >= IDLE_GAP_CORRELATION_THRESHOLD_NANOS) {
                            eyeMetrics.presentStallsWithDecodeIdleGap += 1L
                        }
                    }
                }
                eyeMetrics.lastPresentedAtElapsedNanos = event.presentedAtElapsedNanos
                eyeMetrics.frameReadyToLockStats.record(
                    (event.lockStartedAtElapsedNanos - event.frameStatePublishedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                eyeMetrics.presenterToLockStats.record(
                    (event.lockStartedAtElapsedNanos - event.presenterReceivedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                eyeMetrics.lockCanvasStats.record(
                    (event.lockCompletedAtElapsedNanos - event.lockStartedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                eyeMetrics.drawStats.record(
                    (event.unlockStartedAtElapsedNanos - event.lockCompletedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                eyeMetrics.unlockAndPostStats.record(
                    (event.unlockCompletedAtElapsedNanos - event.unlockStartedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                eyeMetrics.callbackStats.record(
                    (event.presentedAtElapsedNanos - event.unlockCompletedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                eyeMetrics.presenterToPresentStats.record(
                    (event.presentedAtElapsedNanos - event.presenterReceivedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                eyeMetrics.decodeToPresentStats.record(
                    (event.presentedAtElapsedNanos - event.decodedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                eyeMetrics.receiveToPresentStats.record(
                    (event.presentedAtElapsedNanos - event.receivedAtElapsedNanos)
                        .coerceAtLeast(0L),
                )
                recordStereoPairTiming(
                    pendingPairs = pendingPresentPairs,
                    stats = presentSkewStats,
                    frameId = event.frameId,
                    eye = event.eye,
                    timestampNanos = event.presentedAtElapsedNanos,
                )
            }
        }

        fun formatEyeSummary(eye: StereoEye): String {
            synchronized(lock) {
                val eyeMetrics = eyeMetricsByEye.getValue(eye)
                return "recv/present=${eyeMetrics.receivedCount}/${eyeMetrics.presentCount} " +
                    "gaps=${eyeMetrics.receiveGapFrameCount}/${eyeMetrics.presentGapFrameCount} " +
                    "ready=${eyeMetrics.readyNotPresentedCount()} " +
                    "superseded=${eyeMetrics.supersededPendingFrameCount} " +
                    "fps=${formatMetric(eyeMetrics.lastReceiveFps)}/${formatMetric(eyeMetrics.lastPresentFps)} " +
                    "publishToPresenterMs=${eyeMetrics.publishToPresenterStats.summary()} " +
                    "frameReadyToLockMs=${eyeMetrics.frameReadyToLockStats.summary()} " +
                    "presenterToPostMs=${eyeMetrics.presenterToPresentStats.summary()} " +
                    "decodeToPostMs=${eyeMetrics.decodeToPresentStats.summary()} " +
                    "receiveToPostMs=${eyeMetrics.receiveToPresentStats.summary()} " +
                    "stagesMs=q:${eyeMetrics.presenterToLockStats.summary()}," +
                    "lock:${eyeMetrics.lockCanvasStats.summary()}," +
                    "draw:${eyeMetrics.drawStats.summary()}," +
                    "post:${eyeMetrics.unlockAndPostStats.summary()}," +
                    "cb:${eyeMetrics.callbackStats.summary()} " +
                    "intervalMs=${eyeMetrics.presentIntervalStats.summary()} " +
                    "hist=${eyeMetrics.presentIntervalStats.histogramSummary()} " +
                    "lock=${eyeMetrics.presentIntervalStats.quantizationSummary()} " +
                    "stalls=${eyeMetrics.presentStallCount}(" +
                    "q=${eyeMetrics.presentStallsWithQueueSpike}," +
                    "idle=${eyeMetrics.presentStallsWithDecodeIdleGap})"
            }
        }

        fun formatStereoPairSummary(): String {
            synchronized(lock) {
                return "receiveSkewMs=${presenterReceiveSkewStats.summary()} " +
                    "presentSkewMs=${presentSkewStats.summary()}"
            }
        }

        private fun recordStereoPairTiming(
            pendingPairs: LinkedHashMap<Long, StereoPairTiming>,
            stats: RunningDurationStats,
            frameId: Long,
            eye: StereoEye,
            timestampNanos: Long,
        ) {
            val timing = pendingPairs.getOrPut(frameId) { StereoPairTiming() }
            when (eye) {
                StereoEye.Left -> timing.leftAtElapsedNanos = timestampNanos
                StereoEye.Right -> timing.rightAtElapsedNanos = timestampNanos
            }
            val leftAtElapsedNanos = timing.leftAtElapsedNanos
            val rightAtElapsedNanos = timing.rightAtElapsedNanos
            if (leftAtElapsedNanos != null && rightAtElapsedNanos != null) {
                stats.record(abs(leftAtElapsedNanos - rightAtElapsedNanos))
                pendingPairs.remove(frameId)
            } else if (pendingPairs.size > MAX_PENDING_STEREO_PAIR_SAMPLES) {
                val oldestFrameId = pendingPairs.entries.firstOrNull()?.key
                if (oldestFrameId != null) {
                    pendingPairs.remove(oldestFrameId)
                }
            }
        }
    }

    private class EyePresentPathMetrics {
        val receiveRateMeter = FrameRateMeter()
        val presentRateMeter = FrameRateMeter()
        val publishToPresenterStats = RunningDurationStats()
        val frameReadyToLockStats = RunningDurationStats()
        val presenterToLockStats = RunningDurationStats()
        val lockCanvasStats = RunningDurationStats()
        val drawStats = RunningDurationStats()
        val unlockAndPostStats = RunningDurationStats()
        val callbackStats = RunningDurationStats()
        val presenterToPresentStats = RunningDurationStats()
        val decodeToPresentStats = RunningDurationStats()
        val receiveToPresentStats = RunningDurationStats()
        val presentIntervalStats = IntervalJitterStats()
        var receivedCount: Long = 0L
        var presentCount: Long = 0L
        var receiveGapFrameCount: Long = 0L
        var presentGapFrameCount: Long = 0L
        var supersededPendingFrameCount: Long = 0L
        var presentStallCount: Long = 0L
        var presentStallsWithQueueSpike: Long = 0L
        var presentStallsWithDecodeIdleGap: Long = 0L
        var lastReceivedFrameId: Long = -1L
        var lastPresentedFrameId: Long = -1L
        var lastPresentedAtElapsedNanos: Long = 0L
        var lastReceiveFps: Float? = null
        var lastPresentFps: Float? = null

        fun reset() {
            receiveRateMeter.reset()
            presentRateMeter.reset()
            publishToPresenterStats.reset()
            frameReadyToLockStats.reset()
            presenterToLockStats.reset()
            lockCanvasStats.reset()
            drawStats.reset()
            unlockAndPostStats.reset()
            callbackStats.reset()
            presenterToPresentStats.reset()
            decodeToPresentStats.reset()
            receiveToPresentStats.reset()
            presentIntervalStats.reset()
            receivedCount = 0L
            presentCount = 0L
            receiveGapFrameCount = 0L
            presentGapFrameCount = 0L
            supersededPendingFrameCount = 0L
            presentStallCount = 0L
            presentStallsWithQueueSpike = 0L
            presentStallsWithDecodeIdleGap = 0L
            lastReceivedFrameId = -1L
            lastPresentedFrameId = -1L
            lastPresentedAtElapsedNanos = 0L
            lastReceiveFps = null
            lastPresentFps = null
        }

        fun readyNotPresentedCount(): Long {
            return (receivedCount - presentCount).coerceAtLeast(0L)
        }
    }

    private data class StereoPairTiming(
        var leftAtElapsedNanos: Long? = null,
        var rightAtElapsedNanos: Long? = null,
    )

    private class RunningDurationStats {
        private var lastNanos: Long = 0L
        private var totalNanos: Long = 0L
        private var maxNanos: Long = 0L
        private var sampleCount: Long = 0L

        fun reset() {
            lastNanos = 0L
            totalNanos = 0L
            maxNanos = 0L
            sampleCount = 0L
        }

        fun record(durationNanos: Long) {
            lastNanos = durationNanos
            totalNanos += durationNanos
            maxNanos = maxOf(maxNanos, durationNanos)
            sampleCount += 1L
        }

        fun summary(): String {
            return formatDurationSummary(
                lastNanos = lastNanos,
                totalNanos = totalNanos,
                maxNanos = maxNanos,
                sampleCount = sampleCount,
            )
        }

        fun averageMs(): Float? {
            if (sampleCount <= 0L) {
                return null
            }
            return nanosToMilliseconds(totalNanos / sampleCount)
        }
    }

    private class IntervalJitterStats {
        private val histogram = LinkedHashMap<Int, Long>()
        private var lastNanos: Long = 0L
        private var totalNanos: Long = 0L
        private var sampleCount: Long = 0L
        private var meanNanos: Double = 0.0
        private var m2Nanos: Double = 0.0

        fun reset() {
            histogram.clear()
            lastNanos = 0L
            totalNanos = 0L
            sampleCount = 0L
            meanNanos = 0.0
            m2Nanos = 0.0
        }

        fun record(intervalNanos: Long) {
            lastNanos = intervalNanos
            totalNanos += intervalNanos
            sampleCount += 1L
            val delta = intervalNanos.toDouble() - meanNanos
            meanNanos += delta / sampleCount.toDouble()
            val deltaAfterMeanUpdate = intervalNanos.toDouble() - meanNanos
            m2Nanos += delta * deltaAfterMeanUpdate
            val bucketMs = nanosToMilliseconds(intervalNanos)
                .roundToInt()
                .coerceAtLeast(0)
                .coerceAtMost(PRESENT_INTERVAL_HISTOGRAM_MAX_BUCKET_MS)
            histogram[bucketMs] = (histogram[bucketMs] ?: 0L) + 1L
        }

        fun summary(): String {
            if (sampleCount <= 0L) {
                return "--"
            }
            val averageNanos = totalNanos / sampleCount
            return "${formatMetric(nanosToMilliseconds(lastNanos))}/" +
                "${formatMetric(nanosToMilliseconds(averageNanos))}/" +
                "${formatMetric(jitterStdDevMs())}"
        }

        fun histogramSummary(): String {
            if (histogram.isEmpty()) {
                return "--"
            }
            return histogram.entries
                .sortedByDescending { entry -> entry.value }
                .take(3)
                .joinToString(",") { entry ->
                    "${formatBucketLabel(entry.key)}=${entry.value}"
                }
        }

        fun quantizationSummary(): String {
            if (histogram.isEmpty() || sampleCount <= 0L) {
                return "--"
            }
            val dominantBucket = histogram.maxByOrNull { entry -> entry.value } ?: return "--"
            val dominantClusterCount = histogram.entries.sumOf { entry ->
                if (abs(entry.key - dominantBucket.key) <= 1) {
                    entry.value
                } else {
                    0L
                }
            }
            val dominantClusterPercent = (dominantClusterCount * 100f) / sampleCount.toFloat()
            return "${formatBucketLabel(dominantBucket.key)}@" +
                String.format(Locale.US, "%.0f%%", dominantClusterPercent)
        }

        private fun jitterStdDevMs(): Float? {
            if (sampleCount <= 1L) {
                return null
            }
            val varianceNanos = m2Nanos / (sampleCount - 1L).toDouble()
            return (sqrt(varianceNanos) / 1_000_000.0).toFloat()
        }

        private fun formatBucketLabel(bucketMs: Int): String {
            return if (bucketMs >= PRESENT_INTERVAL_HISTOGRAM_MAX_BUCKET_MS) {
                "${PRESENT_INTERVAL_HISTOGRAM_MAX_BUCKET_MS}+ms"
            } else {
                "${bucketMs}ms"
            }
        }
    }

    private fun formatBufferSizeSummary(): String {
        val sampleCount = bufferedFrameSampleCount.get()
        if (sampleCount <= 0L) {
            return "--"
        }
        val averageBufferSize = totalBufferedFrameCount.get().toFloat() / sampleCount.toFloat()
        return "${lastBufferedFrameCount.get()}/" +
            String.format(Locale.US, "%.2f", averageBufferSize) +
            "/${maxBufferedFrameCount.get()}"
    }
}

private fun nanosToMilliseconds(value: Long): Float = value / 1_000_000f

private fun sourceTimestampAgeMs(timestampMs: Long?): Float? {
    val sourceTimestampMs = timestampMs ?: return null
    if (sourceTimestampMs <= 0L) {
        return null
    }
    return (System.currentTimeMillis() - sourceTimestampMs).toFloat()
}

private fun formatMetric(value: Float?): String {
    return value?.let { metric ->
        String.format(Locale.US, "%.2f", metric)
    } ?: "--"
}

private fun formatBitmapReuse(stats: BitmapReuseStats): String {
    val hitRatePercent = stats.reuseHitRatePercent
    return if (hitRatePercent != null) {
        String.format(
            Locale.US,
            "%.1f%% (%d/%d, fallback=%d)",
            hitRatePercent,
            stats.reuseHitCount,
            stats.reuseAttemptCount,
            stats.reuseFallbackCount,
        )
    } else {
        "warming (${stats.decodeCount} decodes)"
    }
}

private fun recordDurationSample(
    lastValue: AtomicLong,
    totalValue: AtomicLong,
    maxValue: AtomicLong,
    durationNanos: Long,
) {
    lastValue.set(durationNanos)
    totalValue.addAndGet(durationNanos)
    updateMaxValue(maxValue, durationNanos)
}

private fun updateMaxValue(
    maxValue: AtomicLong,
    candidate: Long,
) {
    while (true) {
        val currentMax = maxValue.get()
        if (candidate <= currentMax) {
            return
        }
        if (maxValue.compareAndSet(currentMax, candidate)) {
            return
        }
    }
}

private fun formatDurationSummary(
    lastValue: AtomicLong,
    totalValue: AtomicLong,
    maxValue: AtomicLong,
    sampleCount: AtomicLong,
): String {
    val count = sampleCount.get()
    if (count <= 0L) {
        return "--"
    }
    val averageNanos = totalValue.get() / count
    return "${formatMetric(nanosToMilliseconds(lastValue.get()))}/" +
        "${formatMetric(nanosToMilliseconds(averageNanos))}/" +
        "${formatMetric(nanosToMilliseconds(maxValue.get()))}"
}

private fun formatDurationSummary(
    lastNanos: Long,
    totalNanos: Long,
    maxNanos: Long,
    sampleCount: Long,
): String {
    if (sampleCount <= 0L) {
        return "--"
    }
    val averageNanos = totalNanos / sampleCount
    return "${formatMetric(nanosToMilliseconds(lastNanos))}/" +
        "${formatMetric(nanosToMilliseconds(averageNanos))}/" +
        "${formatMetric(nanosToMilliseconds(maxNanos))}"
}

private fun averageFloat(
    first: Float?,
    second: Float?,
): Float? {
    return when {
        first != null && second != null -> (first + second) / 2f
        first != null -> first
        second != null -> second
        else -> null
    }
}

internal data class ZombieSessionSignal(
    val reason: String,
    val sourceHealthText: String,
)

internal data class HealthyStartupProgress(
    val reason: String,
)

internal fun resolveHealthyStartupProgress(
    transportState: String?,
    sourceState: String?,
    transportStatusText: String? = null,
    sourceStatusText: String? = null,
): HealthyStartupProgress? {
    val normalizedTransportRunning = transportState.equals("running", ignoreCase = true)
    val normalizedSourceRunning = sourceState.equals("running", ignoreCase = true)
    val transportIndicatesStartup = transportStatusText.indicatesStartupProgress()
    val sourceIndicatesStartup = sourceStatusText.indicatesStartupProgress()
    return when {
        normalizedTransportRunning && normalizedSourceRunning -> HealthyStartupProgress(
            reason = "transport_running_source_running",
        )
        normalizedTransportRunning && sourceIndicatesStartup -> HealthyStartupProgress(
            reason = "transport_running_source_starting",
        )
        transportIndicatesStartup && sourceIndicatesStartup -> HealthyStartupProgress(
            reason = "startup_status_progressing",
        )
        else -> null
    }
}

internal fun detectZombieSessionSignal(
    messageType: String,
    payload: JSONObject,
): ZombieSessionSignal? {
    val degradedPreview = detectDegradedPreviewTelemetry(
        cameraTelemetry = payload.optJSONObject("cameraTelemetry"),
        statusText = payload.optStringOrNull("statusText"),
        lastError = payload.optStringOrNull("lastError"),
    )
    return detectZombieSessionSignal(
        messageType = messageType,
        stereoFormatNote = payload.optStringOrNull("stereoFormatNote"),
        transportStatusText = payload.optStringOrNull("statusText"),
        transportLastError = payload.optStringOrNull("lastError"),
        sourceState = payload.optStringOrNull("sourceState"),
        sourceStatusText = payload.optStringOrNull("statusText"),
        sourceLastError = payload.optStringOrNull("lastError"),
        captureHealthState = payload.optJSONObject("cameraTelemetry")?.optStringOrNull("captureHealthState"),
        previewStereoHealthy = degradedPreview.previewStereoHealthy,
        monocularFallbackActive = degradedPreview.monocularFallbackActive,
        errorCode = payload.optStringOrNull("code"),
        errorMessage = payload.optStringOrNull("message"),
    )
}

internal fun detectZombieSessionSignal(
    messageType: String,
    stereoFormatNote: String? = null,
    transportStatusText: String? = null,
    transportLastError: String? = null,
    sourceState: String? = null,
    sourceStatusText: String? = null,
    sourceLastError: String? = null,
    captureHealthState: String? = null,
    previewStereoHealthy: Boolean? = null,
    monocularFallbackActive: Boolean = false,
    errorCode: String? = null,
    errorMessage: String? = null,
): ZombieSessionSignal? {
    return when (messageType) {
        "capabilities" -> detectCapabilitiesZombieSignal(stereoFormatNote)
        "transport_status" -> detectTransportZombieSignal(
            statusText = transportStatusText,
            lastError = transportLastError,
        )
        "source_status" -> detectSourceZombieSignal(
            sourceState = sourceState,
            statusText = sourceStatusText,
            lastError = sourceLastError,
            captureHealthState = captureHealthState,
            previewStereoHealthy = previewStereoHealthy,
            monocularFallbackActive = monocularFallbackActive,
        )
        "error" -> detectErrorZombieSignal(
            code = errorCode,
            message = errorMessage,
        )
        else -> null
    }
}

private fun detectCapabilitiesZombieSignal(stereoFormatNote: String?): ZombieSessionSignal? {
    // Capabilities are advisory only. The current backend can advertise a control-plane bridge note
    // before source startup completes, so defer any non-live classification until stronger evidence
    // arrives via source_status, error, transport denial, or the first-frame timeout.
    return null
}

private fun detectTransportZombieSignal(
    statusText: String?,
    lastError: String?,
): ZombieSessionSignal? {
    return when {
        statusText.indicatesMonocularFallback() || lastError.indicatesMonocularFallback() -> null
        statusText.indicatesControlPlaneOnly() || lastError.indicatesControlPlaneOnly() -> ZombieSessionSignal(
            reason = "Transport reported a control-plane-only session without live stereo frames.",
            sourceHealthText = "Control-plane only",
        )
        statusText.indicatesExplicitPreviewDenied() || lastError.indicatesExplicitPreviewDenied() -> ZombieSessionSignal(
            reason = "Visible preview was denied, so live stereo frames cannot start.",
            sourceHealthText = "Preview unavailable",
        )
        else -> null
    }
}

private fun detectSourceZombieSignal(
    sourceState: String?,
    statusText: String?,
    lastError: String?,
    captureHealthState: String?,
    previewStereoHealthy: Boolean?,
    monocularFallbackActive: Boolean,
): ZombieSessionSignal? {
    return when {
        monocularFallbackActive ||
            statusText.indicatesMonocularFallback() ||
            lastError.indicatesMonocularFallback() -> null
        previewStereoHealthy == false &&
            !sourceState.equals("error", ignoreCase = true) &&
            !captureHealthState.equals("terminal_failure", ignoreCase = true) -> null
        statusText.indicatesExplicitPreviewDenied() ||
            lastError.indicatesExplicitPreviewDenied() -> ZombieSessionSignal(
                reason = "Visible preview was denied, so live stereo frames cannot start.",
                sourceHealthText = "Preview unavailable",
            )
        captureHealthState.equals("terminal_failure", ignoreCase = true) ||
            statusText.indicatesPreviewPublisherFailure() ||
            lastError.indicatesPreviewPublisherFailure() -> ZombieSessionSignal(
                reason = "Preview publisher failed before the first live stereo frame arrived.",
                sourceHealthText = "Preview failed",
            )
        sourceState.equals("error", ignoreCase = true) -> ZombieSessionSignal(
            reason = "The stream source entered an error state before live stereo started.",
            sourceHealthText = "Source error",
        )
        else -> null
    }
}

private fun detectErrorZombieSignal(
    code: String?,
    message: String?,
): ZombieSessionSignal? {
    return when {
        message.indicatesMonocularFallback() -> null
        code.equals("source_provider_error", ignoreCase = true) ||
            message.indicatesPreviewPublisherFailure() -> ZombieSessionSignal(
                reason = "The sender source provider failed before the first live stereo frame arrived.",
                sourceHealthText = "Source error",
            )
        message.indicatesControlPlaneOnly() -> ZombieSessionSignal(
            reason = "The sender is running in control-plane-only mode without live stereo frames.",
            sourceHealthText = "Control-plane only",
        )
        message.indicatesExplicitPreviewDenied() -> ZombieSessionSignal(
            reason = "Visible preview was denied, so live stereo frames cannot start.",
            sourceHealthText = "Preview unavailable",
        )
        else -> null
    }
}

private fun JSONObject.optStringOrNull(name: String): String? {
    return optString(name)
        .takeIf(String::isNotBlank)
}

private fun JSONObject.optBooleanOrNull(name: String): Boolean? {
    if (!has(name) || isNull(name)) {
        return null
    }
    return when (val rawValue = opt(name)) {
        is Boolean -> rawValue
        is String -> rawValue.toBooleanStrictOrNull()
        else -> null
    }
}

private fun JetsonControlPatch.toStatePatch(): JetsonControlState {
    return JetsonControlState(
        mode = mode,
        brightness = brightness,
        gain = gain,
        edgeThreshold = edgeThreshold,
    )
}

private fun JetsonControlState.applyPatch(patch: JetsonControlPatch): JetsonControlState {
    return copy(
        mode = patch.mode ?: mode,
        brightness = patch.brightness ?: brightness,
        gain = patch.gain ?: gain,
        edgeThreshold = patch.edgeThreshold ?: edgeThreshold,
    )
}

private fun String?.indicatesControlPlaneOnly(): Boolean {
    val text = this ?: return false
    return text.contains("continuous stereo_frame transport is intentionally disabled", ignoreCase = true) ||
        text.contains("control-plane only", ignoreCase = true) ||
        text.contains("control-plane-only", ignoreCase = true) ||
        text.contains("control-plane bridge", ignoreCase = true)
}

private fun String?.indicatesStartupProgress(): Boolean {
    val text = this ?: return false
    return text.contains("starting jetson preview publisher", ignoreCase = true) ||
        text.contains("starting camera provider", ignoreCase = true) ||
        text.contains("preview publisher", ignoreCase = true) ||
        text.contains("camera provider", ignoreCase = true) ||
        text.contains("awaiting first frame", ignoreCase = true)
}

private data class DegradedPreviewTelemetry(
    val previewStereoHealthy: Boolean? = null,
    val monocularFallbackActive: Boolean = false,
    val monocularFallbackReason: String? = null,
    val previewSourceEye: String? = null,
    val previewMissingEye: String? = null,
    val previewDuplicateSourceEye: String? = null,
    val previewMonocularModeHint: String? = null,
    val previewMonocularDisplayModeHint: String? = null,
)

private fun detectDegradedPreviewTelemetry(
    cameraTelemetry: JSONObject?,
    statusText: String?,
    lastError: String?,
): DegradedPreviewTelemetry {
    val previewStereoHealthy = cameraTelemetry?.optBooleanOrNull("previewStereoHealthy")
        ?: cameraTelemetry?.optBooleanOrNull("preview_stereo_healthy")
    val previewSingleCameraFallbackActive =
        cameraTelemetry?.optBooleanOrNull("previewSingleCameraFallbackActive") == true ||
            cameraTelemetry?.optBooleanOrNull("preview_single_camera_fallback_active") == true
    val previewSourceEye = cameraTelemetry?.optStringOrNull("previewSourceEye")
        ?.normalizePreviewEyeToken()
        ?: cameraTelemetry?.optStringOrNull("preview_source_eye")?.normalizePreviewEyeToken()
    val previewMissingEye = cameraTelemetry?.optStringOrNull("previewMissingEye")
        ?.normalizePreviewEyeToken()
        ?: cameraTelemetry?.optStringOrNull("preview_missing_eye")?.normalizePreviewEyeToken()
    val previewDuplicateSourceEye = cameraTelemetry?.optStringOrNull("previewDuplicateSourceEye")
        ?.normalizePreviewEyeToken()
        ?: cameraTelemetry?.optStringOrNull("preview_duplicate_source_eye")?.normalizePreviewEyeToken()
    val previewMonocularModeHint = cameraTelemetry?.optStringOrNull("previewMonocularModeHint")
        ?: cameraTelemetry?.optStringOrNull("preview_monocular_mode_hint")
    val previewMonocularDisplayModeHint = cameraTelemetry?.optStringOrNull("previewMonocularDisplayModeHint")
        ?: cameraTelemetry?.optStringOrNull("preview_monocular_display_mode_hint")
    val explicitMonocularFallbackActive =
        previewSingleCameraFallbackActive ||
            cameraTelemetry?.optBooleanOrNull("singleCameraFallbackActive") == true ||
            cameraTelemetry?.optBooleanOrNull("single_camera_fallback_active") == true ||
            cameraTelemetry?.optBooleanOrNull("monocularFallbackActive") == true ||
            cameraTelemetry?.optBooleanOrNull("monocular_fallback_active") == true ||
            cameraTelemetry?.optBooleanOrNull("mirroredToStereoOutputs") == true ||
            cameraTelemetry?.optBooleanOrNull("mirrored_to_stereo_outputs") == true
    val previewTelemetryIndicatesFallback = previewSingleCameraFallbackActive ||
        previewMonocularModeHint != null ||
        previewMonocularDisplayModeHint != null ||
        (
            previewStereoHealthy == false &&
                (
                    previewSourceEye != null ||
                        previewMissingEye != null ||
                        previewDuplicateSourceEye != null
                    )
            )
    val genericFallbackReason = cameraTelemetry?.optStringOrNull("fallbackReason")
        ?: cameraTelemetry?.optStringOrNull("fallback_reason")
    val explicitMonocularFallbackReason = cameraTelemetry?.optStringOrNull("singleCameraFallbackReason")
        ?: cameraTelemetry?.optStringOrNull("single_camera_fallback_reason")
        ?: cameraTelemetry?.optStringOrNull("monocularFallbackReason")
        ?: cameraTelemetry?.optStringOrNull("monocular_fallback_reason")
        ?: buildPreviewMonocularFallbackReason(
            sourceEye = previewSourceEye,
            missingEye = previewMissingEye,
            duplicateSourceEye = previewDuplicateSourceEye,
        )
        ?: genericFallbackReason?.takeIf { it.indicatesMonocularFallback() }
    val monocularFallbackReason = explicitMonocularFallbackReason
        ?: statusText?.takeIf { it.indicatesMonocularFallback() }
        ?: lastError?.takeIf { it.indicatesMonocularFallback() }
    val monocularFallbackActive = explicitMonocularFallbackActive ||
        previewTelemetryIndicatesFallback ||
        monocularFallbackReason != null ||
        (
            previewStereoHealthy == false &&
                cameraTelemetry?.optBooleanOrNull("fallbackActive") == true
            )
    return DegradedPreviewTelemetry(
        previewStereoHealthy = previewStereoHealthy,
        monocularFallbackActive = monocularFallbackActive,
        monocularFallbackReason = monocularFallbackReason,
        previewSourceEye = previewSourceEye,
        previewMissingEye = previewMissingEye,
        previewDuplicateSourceEye = previewDuplicateSourceEye,
        previewMonocularModeHint = previewMonocularModeHint,
        previewMonocularDisplayModeHint = previewMonocularDisplayModeHint,
    )
}

private fun buildPreviewMonocularFallbackReason(
    sourceEye: String?,
    missingEye: String?,
    duplicateSourceEye: String?,
): String? {
    val normalizedSourceEye = sourceEye?.normalizePreviewEyeToken() ?: return null
    val normalizedDuplicateSourceEye = duplicateSourceEye?.normalizePreviewEyeToken() ?: normalizedSourceEye
    val normalizedMissingEye = missingEye?.normalizePreviewEyeToken()
    val sourceLabel = humanizePreviewEyeToken(normalizedSourceEye)
    val duplicateLabel = humanizePreviewEyeToken(normalizedDuplicateSourceEye)
    return if (normalizedMissingEye != null) {
        "$sourceLabel eye is live; ${humanizePreviewEyeToken(normalizedMissingEye)} eye is duplicated from $duplicateLabel."
    } else {
        "$sourceLabel eye is live; helper eye is duplicated from $duplicateLabel."
    }
}

private fun String.normalizePreviewEyeToken(): String {
    return trim()
        .lowercase()
        .replace("_eye", "")
        .replace("eye_", "")
        .replace("eye", "")
        .trim('_', '-', ' ')
}

private fun humanizePreviewEyeToken(value: String): String {
    return when (value.normalizePreviewEyeToken()) {
        "left" -> "Left"
        "right" -> "Right"
        else -> value.replaceFirstChar { first ->
            if (first.isLowerCase()) {
                first.titlecase()
            } else {
                first.toString()
            }
        }
    }
}

private fun buildMonocularFallbackStatusText(reason: String?): String {
    val normalizedReason = reason
        ?.trim()
        ?.takeIf(String::isNotBlank)
    return when {
        normalizedReason == null -> "Monocular fallback active. Live view is mirrored to both eyes."
        normalizedReason.indicatesMonocularFallback() -> normalizedReason
        else -> "Monocular fallback active. $normalizedReason"
    }
}

private fun String?.indicatesMonocularFallback(): Boolean {
    val text = this ?: return false
    return text.contains("monocular fallback", ignoreCase = true) ||
        text.contains("single-camera fallback", ignoreCase = true) ||
        text.contains("single camera fallback", ignoreCase = true) ||
        text.contains("single-eye measurement mode", ignoreCase = true) ||
        text.contains("single eye measurement mode", ignoreCase = true) ||
        text.contains("mirrored_to_stereo_outputs=true", ignoreCase = true) ||
        text.contains("mirrored to stereo outputs", ignoreCase = true) ||
        (
            text.contains("mirrored", ignoreCase = true) &&
                text.contains("stereo", ignoreCase = true)
            ) ||
        (
            text.contains("mirror", ignoreCase = true) &&
                text.contains("both eye", ignoreCase = true)
            )
}

private fun String.indicatesStereoDegraded(): Boolean {
    return this.indicatesMonocularFallback() ||
        this.contains("stereo degraded", ignoreCase = true) ||
        this.contains("preview stereo unhealthy", ignoreCase = true) ||
        this.contains("previewStereoHealthy=false", ignoreCase = true)
}

private fun String?.indicatesExplicitPreviewDenied(): Boolean {
    val text = this ?: return false
    return text.contains("preview denied", ignoreCase = true) ||
        (
            text.contains("preview", ignoreCase = true) &&
                text.contains("denied", ignoreCase = true)
            )
}

private fun String?.indicatesPreviewPublisherFailure(): Boolean {
    val text = this ?: return false
    return text.contains("preview publisher failed", ignoreCase = true) ||
        text.contains("source provider failed", ignoreCase = true) ||
        text.contains("terminal_failure", ignoreCase = true) ||
        text.contains("eos unexpectedly", ignoreCase = true)
}

private fun String?.toTraceValue(maxLength: Int = 180): String {
    val normalized = this
        ?.replace('\n', ' ')
        ?.replace('\r', ' ')
        ?.trim()
        .orEmpty()
    if (normalized.isBlank()) {
        return "-"
    }
    return if (normalized.length <= maxLength) {
        normalized
    } else {
        normalized.take(maxLength) + "..."
    }
}

private fun Throwable.toTraceValue(): String {
    return "${javaClass.simpleName}:${message.toTraceValue(140)}"
}

private fun humanizeToken(raw: String): String {
    return raw
        .replace('_', ' ')
        .lowercase()
        .split(' ')
        .filter(String::isNotBlank)
        .joinToString(" ") { token ->
            token.replaceFirstChar { first ->
                if (first.isLowerCase()) {
                    first.titlecase()
                } else {
                    first.toString()
                }
            }
        }
}

private fun String.shouldYieldHealthyOnFirstLiveFrame(): Boolean {
    return this.equals("Idle", ignoreCase = true) ||
        this.equals("Connecting", ignoreCase = true) ||
        this.equals("Awaiting stream", ignoreCase = true) ||
        this.equals("Reconnecting", ignoreCase = true) ||
        this.equals("Connection closing", ignoreCase = true) ||
        this.equals("Connection lost", ignoreCase = true) ||
        this.equals("Disconnected", ignoreCase = true)
}
