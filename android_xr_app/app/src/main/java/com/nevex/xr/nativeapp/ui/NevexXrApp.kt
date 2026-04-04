package com.nevex.xr.nativeapp.ui

import android.content.Context
import android.os.Build
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color as AndroidColor
import android.graphics.Paint
import android.graphics.Rect
import android.graphics.RectF
import android.os.SystemClock
import android.util.Log
import android.view.SurfaceHolder
import android.view.SurfaceView
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas as ComposeCanvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionInRoot
import androidx.compose.ui.layout.positionInWindow
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.sp
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.xr.runtime.Session
import androidx.xr.compose.platform.LocalSession
import androidx.xr.compose.spatial.Subspace
import androidx.xr.compose.subspace.MovePolicy
import androidx.xr.compose.subspace.ResizePolicy
import androidx.xr.compose.subspace.SpatialExternalSurface
import androidx.xr.compose.subspace.SpatialExternalSurfaceScope
import androidx.xr.compose.subspace.SpatialPanel
import androidx.xr.compose.subspace.SpatialRow
import androidx.xr.compose.subspace.SpatialSpacer
import androidx.xr.compose.subspace.StereoMode
import androidx.xr.compose.subspace.SubspaceComposable
import androidx.xr.compose.subspace.layout.SubspaceModifier
import androidx.xr.compose.subspace.layout.height as subspaceHeight
import androidx.xr.compose.subspace.layout.width as subspaceWidth
import androidx.xr.scenecore.scene
import com.nevex.xr.nativeapp.PresenterExperimentMode
import com.nevex.xr.nativeapp.R
import com.nevex.xr.nativeapp.stream.JetsonLifecycle
import com.nevex.xr.nativeapp.stream.StereoEye
import com.nevex.xr.nativeapp.stream.StereoEyeFramePresentedEvent
import com.nevex.xr.nativeapp.stream.StereoEyePresenterReceiveEvent
import com.nevex.xr.nativeapp.stream.StereoFrameLayoutHint
import com.nevex.xr.nativeapp.stream.StereoPresentationTarget
import com.nevex.xr.nativeapp.ui.boot.BootSequenceOverlay
import com.nevex.xr.nativeapp.ui.menu.MenuOverlayPanel
import com.nevex.xr.nativeapp.ui.overlay.HeadsetOperatorControlActions
import com.nevex.xr.nativeapp.ui.overlay.HeadsetOperatorControlOverlay
import com.nevex.xr.nativeapp.ui.overlay.LiveViewOverlayLayer
import com.nevex.xr.nativeapp.ui.overlay.VisibleEdgeDetectOverlay
import com.nevex.xr.nativeapp.ui.state.CaptureFeedbackTone
import com.nevex.xr.nativeapp.ui.state.CaptureFeedbackUiState
import com.nevex.xr.nativeapp.ui.state.CaptureShellUiState
import com.nevex.xr.nativeapp.ui.state.HeadsetControlMode
import com.nevex.xr.nativeapp.ui.state.HeadsetControlUiState
import com.nevex.xr.nativeapp.ui.state.MonocularDisplayMode
import com.nevex.xr.nativeapp.ui.state.MissionProfile
import com.nevex.xr.nativeapp.ui.state.NevexMenuScreen
import com.nevex.xr.nativeapp.ui.state.NevexMenuUiState
import com.nevex.xr.nativeapp.ui.state.OverlayUiState
import com.nevex.xr.nativeapp.ui.state.BootSequenceUiState
import com.nevex.xr.nativeapp.ui.state.ThermalOverlayMode
import com.nevex.xr.nativeapp.ui.theme.NevexAccent
import com.nevex.xr.nativeapp.ui.theme.NevexBackground
import com.nevex.xr.nativeapp.ui.theme.NevexBackgroundDeep
import com.nevex.xr.nativeapp.ui.theme.NevexBorder
import com.nevex.xr.nativeapp.ui.theme.NevexDanger
import com.nevex.xr.nativeapp.ui.theme.NevexPanel
import com.nevex.xr.nativeapp.ui.theme.NevexPanelStrong
import com.nevex.xr.nativeapp.ui.theme.NevexSuccess
import com.nevex.xr.nativeapp.ui.theme.NevexTextPrimary
import com.nevex.xr.nativeapp.ui.theme.NevexTextSecondary
import com.nevex.xr.nativeapp.ui.theme.NevexTheme
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import kotlin.math.absoluteValue
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch

private enum class StereoEyePanel(
    val title: String,
    val eyeId: StereoEye,
) {
    Left("Left eye", StereoEye.Left),
    Right("Right eye", StereoEye.Right),
}

private const val UI_LOG_TAG = "NevexXrUi"
private const val EYE_UPDATE_LOG_INTERVAL_FRAMES = 300L
private const val EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES = 60L
private const val EYE_DISPLAY_ROTATION_DEGREES = 90f
private const val FORCE_FULLSCREEN_HEADSET_COMPOSE_PATH = true
private const val FULLSCREEN_COMPOSE_IMAGE_ROTATION_DEGREES = 270f
private const val FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES =
    EYE_DISPLAY_ROTATION_DEGREES + FULLSCREEN_COMPOSE_IMAGE_ROTATION_DEGREES
private const val FORCE_HEADSET_OPERATOR_OVERLAY_VISIBLE_FOR_DEBUG = true
private const val ENABLE_LOCAL_XR_EDGE_RENDERER_FALLBACK = false
// IMMERSIVE: headset rendering now uses a single stereoscopic XR surface.
private val HeadsetImmersiveStereoSurfaceWidth = 1608.dp
private val HeadsetImmersiveStereoSurfaceHeight = 600.dp
private const val HeadsetImmersiveEyeViewportWidthFraction = 0.64f
private const val HeadsetImmersiveEyeCenterShiftFraction =
    (1f - HeadsetImmersiveEyeViewportWidthFraction) * 0.5f
private val HeadsetImmersiveVerticalBias = 0.dp
private val HeadsetImmersiveLeftImageBias = 0.dp
private val HeadsetImmersiveRightImageBias = 0.dp
private const val HeadsetImmersiveImageScale = 1f
private val HeadsetImmersiveOverlayOffsetY = 96.dp
private val StereoBinocularPanelWidth = 1608.dp
private val StereoBinocularPanelHeight = 600.dp
private val StereoBinocularEyeSpacing = 48.dp
private val StereoBinocularFramePadding = 20.dp
private val StereoOverlayMenuWidth = 420.dp
private val StereoMenuPanelWidth = 480.dp
private val StereoMenuPanelHeight = 720.dp
private const val STREAM_HEALTH_STALE_THRESHOLD_NANOS = 850_000_000L
private const val STREAM_HEALTH_CONNECTED_PULSE_MS = 1_200L
private const val STREAM_HEALTH_PULSE_INTERVAL_MS = 250L
private const val MONOCULAR_SYNTHETIC_GRID_COLUMNS = 12
private const val MONOCULAR_SYNTHETIC_GRID_ROWS = 7
private val StreamHealthAmber = Color(0xFFC8A14A)

private data class MonocularSyntheticRenderProfile(
    val maxSourceShiftFraction: Float,
    val overscanScale: Float,
)

private data class QuarterTurnDrawGeometry(
    val drawWidth: Float,
    val drawHeight: Float,
    val left: Float,
    val top: Float,
    val right: Float,
    val bottom: Float,
    val centerOffsetX: Float = 0f,
    val centerOffsetY: Float = 0f,
)

@Composable
fun NevexXrApp(
    autoConnectOnStart: Boolean = false,
    autoConnectHost: String? = null,
    previewBootModeOnStart: Boolean = false,
    initialPresenterExperimentMode: PresenterExperimentMode = PresenterExperimentMode.NormalBitmap,
    viewModel: NevexXrViewModel = viewModel(),
) {
    val uiState by viewModel.uiState.collectAsState()
    val menuUiState by viewModel.menuUiState.collectAsState()
    val overlayUiState by viewModel.overlayUiState.collectAsState()
    val bootSequenceUiState by viewModel.bootSequenceUiState.collectAsState()
    val captureShellUiState by viewModel.captureShellUiState.collectAsState()
    val headsetControlUiState by viewModel.headsetControlUiState.collectAsState()
    val operatorPreferencesReady by viewModel.operatorPreferencesReady.collectAsState()
    val appContext = LocalContext.current.applicationContext
    val session = LocalSession.current
    val presentationTarget = resolvePresentationTarget(session)
    val useHeadsetFullscreenComposePath = shouldUseHeadsetFullscreenComposePath(session)
    var autoConnectTriggered by remember { mutableStateOf(false) }
    var previewBootConfigured by remember(previewBootModeOnStart) {
        mutableStateOf(!previewBootModeOnStart)
    }
    var lastFullSpaceRequestSessionIdentity by remember { mutableStateOf<Int?>(null) }

    LaunchedEffect(initialPresenterExperimentMode) {
        viewModel.setPresenterExperimentMode(initialPresenterExperimentMode)
        Log.i(
            UI_LOG_TAG,
            "Presenter experiment mode initialized to ${initialPresenterExperimentMode.wireValue}",
        )
    }

    LaunchedEffect(appContext) {
        viewModel.ensureOperatorPreferencesStoreInitialized(appContext)
        viewModel.ensureSoundManagerInitialized(appContext)
        viewModel.ensureSnapshotStoreInitialized(appContext)
        viewModel.ensureThermalCalibrationStoreInitialized(appContext)
        viewModel.ensureViewingPreferencesStoreInitialized(
            context = appContext,
            restoreViewingModeOnStartup = false,
        )
        viewModel.ensureBootSequenceStarted()
    }

    LaunchedEffect(previewBootModeOnStart, autoConnectHost, previewBootConfigured) {
        if (!previewBootModeOnStart || previewBootConfigured) {
            return@LaunchedEffect
        }

        viewModel.preparePreviewBootMode(autoConnectHost)
        previewBootConfigured = true
    }

    LaunchedEffect(
        autoConnectOnStart,
        autoConnectHost,
        autoConnectTriggered,
        previewBootConfigured,
        operatorPreferencesReady,
        menuUiState.settings.autoConnectOnStartup,
        uiState.connected,
        uiState.hasLiveFrame,
        uiState.lifecycle,
    ) {
        if (
            !previewBootConfigured ||
            !operatorPreferencesReady ||
            !(autoConnectOnStart || menuUiState.settings.autoConnectOnStartup) ||
            autoConnectTriggered ||
            uiState.connected ||
            uiState.hasLiveFrame ||
            uiState.lifecycle == JetsonLifecycle.Connecting ||
            uiState.lifecycle == JetsonLifecycle.WebSocketOpen
        ) {
            return@LaunchedEffect
        }

        autoConnectHost
            ?.trim()
            ?.takeIf { host -> host.isNotEmpty() }
            ?.let(viewModel::onEndpointHostChanged)
        autoConnectTriggered = true
        Log.i(UI_LOG_TAG, "Auto-connect launch hook engaged for operator startup")
        viewModel.connect()
    }

    LaunchedEffect(
        session,
        presentationTarget,
        useHeadsetFullscreenComposePath,
        uiState.hasLiveFrame,
        uiState.lifecycleText,
    ) {
        val sessionIdentity = session?.let(System::identityHashCode)
        Log.i(
            UI_LOG_TAG,
            "XR SESSION STARTUP sessionPresent=${session != null} " +
                "sessionId=${sessionIdentity ?: -1} " +
                "headsetFullscreen=$useHeadsetFullscreenComposePath " +
                "target=${presentationTarget.toPanelLogLabel()} " +
                "hasLiveFrame=${uiState.hasLiveFrame} " +
                "lifecycle=${uiState.lifecycleText}",
        )
    }

    LaunchedEffect(session, presentationTarget, useHeadsetFullscreenComposePath) {
        val activeSession = session ?: run {
            lastFullSpaceRequestSessionIdentity = null
            return@LaunchedEffect
        }
        if (!useHeadsetFullscreenComposePath && presentationTarget != StereoPresentationTarget.SpatialPanels) {
            Log.i(
                UI_LOG_TAG,
                "XR SESSION STARTUP staying non-spatial: " +
                    "headsetFullscreen=$useHeadsetFullscreenComposePath " +
                    "target=${presentationTarget.toPanelLogLabel()}",
            )
            return@LaunchedEffect
        }
        val sessionIdentity = System.identityHashCode(activeSession)
        if (lastFullSpaceRequestSessionIdentity == sessionIdentity) {
            return@LaunchedEffect
        }
        val requestReason = if (useHeadsetFullscreenComposePath) {
            "headset_fullscreen_session_ready"
        } else {
            "spatial_panels_session_ready"
        }
        runCatching {
            Log.i(
                UI_LOG_TAG,
                "Requesting Full Space as soon as XR session is ready: " +
                    "reason=$requestReason sessionId=$sessionIdentity " +
                    "target=${presentationTarget.toPanelLogLabel()}",
            )
            activeSession.scene.requestFullSpaceMode()
            lastFullSpaceRequestSessionIdentity = sessionIdentity
        }.onFailure { error ->
            Log.w(
                UI_LOG_TAG,
                "Full Space request failed during XR session startup: " +
                    "reason=$requestReason sessionId=$sessionIdentity",
                error,
            )
        }
    }

    LaunchedEffect(uiState.presenterExperimentMode) {
        Log.i(
            UI_LOG_TAG,
            "Presenter experiment mode active: ${uiState.presenterExperimentMode.wireValue}",
        )
    }

    LaunchedEffect(uiState.hasLiveFrame, presentationTarget, session, uiState.lifecycleText) {
        Log.i(
            UI_LOG_TAG,
            "Render branch update: hasLiveFrame=${uiState.hasLiveFrame} " +
                "target=${presentationTarget.toPanelLogLabel()} sessionPresent=${session != null} " +
                "lifecycle=${uiState.lifecycleText}",
        )
    }

    val headsetControlActions = HeadsetOperatorControlActions(
        onToggleVisibility = viewModel::toggleHeadsetControlVisibility,
        onSetMode = viewModel::setHeadsetControlMode,
        onBrightnessChange = viewModel::setBrightness,
        onGainChange = viewModel::setHeadsetGain,
        onEdgeThresholdChange = viewModel::setHeadsetEdgeThreshold,
        onBrightnessStep = viewModel::nudgeHeadsetBrightness,
        onGainStep = viewModel::nudgeHeadsetGain,
        onEdgeThresholdStep = viewModel::nudgeHeadsetEdgeThreshold,
        onSnapshot = viewModel::requestBackendSnapshot,
        onToggleRecording = {
            if (captureShellUiState.recordingActive) {
                viewModel.stopRecording()
            } else {
                viewModel.startRecording()
            }
        },
        onResetUi = viewModel::resetHeadsetControlOverlay,
    )
    // DEBUG: force operator overlay visible for validation
    val headsetOverlayUiState = if (FORCE_HEADSET_OPERATOR_OVERLAY_VISIBLE_FOR_DEBUG) {
        headsetControlUiState.copy(visible = true)
    } else {
        headsetControlUiState
    }
    val headsetOverlayActions = if (FORCE_HEADSET_OPERATOR_OVERLAY_VISIBLE_FOR_DEBUG) {
        headsetControlActions.copy(onToggleVisibility = {})
    } else {
        headsetControlActions
    }

    NevexTheme {
        val menuOverlayContent: @Composable (Modifier) -> Unit = { modifier ->
            MenuOverlayPanel(
                menuUiState = menuUiState,
                captureUiState = captureShellUiState,
                overlayUiState = overlayUiState,
                onSelectIndex = viewModel::selectMenuIndex,
                onCycleViewingMode = viewModel::cyclePrimaryViewingMode,
                onSetViewingMode = viewModel::setPrimaryViewingMode,
                onOpenMissionProfiles = viewModel::openMissionProfilesMenu,
                onOpenCapture = viewModel::openCaptureMenu,
                onCaptureSnapshot = viewModel::captureSnapshot,
                onToggleRecording = {
                    if (captureShellUiState.recordingActive) {
                        viewModel.stopRecording()
                    } else {
                        viewModel.startRecording()
                    }
                },
                onCloseMenu = viewModel::onStartResumeView,
                onSetMissionProfile = viewModel::setMissionProfile,
                onOpenSettings = viewModel::openSettingsMenu,
                onOpenDisplaySettings = viewModel::openDisplaySettingsMenu,
                onOpenThermalPresentation = viewModel::openThermalPresentationMenu,
                onOpenThermalAlignment = viewModel::openThermalAlignmentMenu,
                onOpenThermalAutoCalibration = viewModel::openThermalAutoCalibrationMenu,
                onOpenSystemStatus = viewModel::openSystemStatusMenu,
                onReturnMain = viewModel::returnToMainMenu,
                onReturnSettings = viewModel::returnToSettingsMenu,
                onReturnDisplay = viewModel::returnToDisplaySettingsMenu,
                onReturnThermalAlignment = viewModel::returnToThermalAlignmentMenu,
                onOverlayOpacityChange = viewModel::setOverlayOpacity,
                onSoundVolumeChange = viewModel::setSoundVolume,
                onAutoConnectToggle = viewModel::setStartupAutoConnectEnabled,
                onRestoreDefaults = viewModel::restoreOperatorDefaults,
                onReticleToggle = viewModel::setReticleEnabled,
                onGridToggle = viewModel::setGridEnabled,
                onBoundingBoxesToggle = viewModel::setBoundingBoxesEnabled,
                onCycleMonocularDisplayMode = viewModel::cycleMonocularDisplayMode,
                onForceMonocularTestingToggle = viewModel::setForceMonocularForTestingEnabled,
                onCycleThermalMode = viewModel::cycleThermalMode,
                onThermalPreviewModeToggle = viewModel::setThermalPreviewModeEnabled,
                onCycleThermalPreviewOpacityPreset = viewModel::cycleThermalPreviewOpacityPreset,
                onSetThermalVisualMode = viewModel::setThermalVisualMode,
                onSelectPreparedThermalMode = { viewModel.selectMenuIndex(it); viewModel.activateSelectedMenuItem() },
                onCycleThermalAlignmentAdjustmentMode = viewModel::cycleThermalAlignmentAdjustmentMode,
                onThermalOffsetXChange = viewModel::setThermalOffsetX,
                onThermalOffsetYChange = viewModel::setThermalOffsetY,
                onThermalScaleChange = viewModel::setThermalScale,
                onCenterThermalAlignment = viewModel::centerThermalOffsets,
                onResetThermalAlignment = viewModel::resetThermalTransform,
                modifier = modifier,
            )
        }
        if (useHeadsetFullscreenComposePath) {
            HeadsetFullscreenStereoSurfaceScreen(
                uiState = uiState,
                overlayUiState = overlayUiState,
                headsetControlUiState = headsetOverlayUiState,
                leftEyeUiState = viewModel.leftEyeUiState,
                rightEyeUiState = viewModel.rightEyeUiState,
            )
            return@NevexTheme
        }

        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(premiumBackdropBrush()),
        ) {
            if (uiState.hasLiveFrame) {
                if (presentationTarget == StereoPresentationTarget.SpatialPanels) {
                    StereoLiveSpace(
                        uiState = uiState,
                        menuUiState = menuUiState,
                        captureUiState = captureShellUiState,
                        overlayUiState = overlayUiState,
                        frameUiState = viewModel.frameUiState,
                        leftEyeUiState = viewModel.leftEyeUiState,
                        rightEyeUiState = viewModel.rightEyeUiState,
                        presentationTarget = presentationTarget,
                        menuOverlayContent = menuOverlayContent,
                        onDisconnect = viewModel::disconnect,
                        onToggleMenu = viewModel::toggleMenuVisibility,
                        onToggleDiagnostics = viewModel::toggleDiagnostics,
                        onTogglePerformanceInstrumentation = viewModel::togglePerformanceInstrumentation,
                        onCyclePresenterExperimentMode = viewModel::cyclePresenterExperimentMode,
                        onEyePresenterFrameReceived = viewModel::onEyePresenterFrameReceived,
                        onFramePresented = viewModel::onFramePresented,
                    )
                } else {
                    StereoFallbackScreen(
                        uiState = uiState,
                        menuUiState = menuUiState,
                        overlayUiState = overlayUiState,
                        frameUiState = viewModel.frameUiState,
                        leftEyeUiState = viewModel.leftEyeUiState,
                        rightEyeUiState = viewModel.rightEyeUiState,
                        presentationTarget = presentationTarget,
                        menuOverlayContent = menuOverlayContent,
                        onDisconnect = viewModel::disconnect,
                        onToggleMenu = viewModel::toggleMenuVisibility,
                        onToggleDiagnostics = viewModel::toggleDiagnostics,
                        onTogglePerformanceInstrumentation = viewModel::togglePerformanceInstrumentation,
                        onCyclePresenterExperimentMode = viewModel::cyclePresenterExperimentMode,
                        onEyePresenterFrameReceived = viewModel::onEyePresenterFrameReceived,
                        onFramePresented = viewModel::onFramePresented,
                    )
                }
            } else {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .pointerInput(menuUiState.isMenuVisible) {
                            detectTapGestures(
                                onLongPress = { viewModel.toggleMenuVisibility() },
                                onTap = {
                                    if (menuUiState.isMenuVisible) {
                                        viewModel.toggleMenuVisibility()
                                    }
                                },
                            )
                        },
                ) {
                    ConnectScreen(
                        uiState = uiState,
                        autoConnectEnabled = menuUiState.settings.autoConnectOnStartup || autoConnectOnStart,
                        onHostChanged = viewModel::onEndpointHostChanged,
                        onConnect = viewModel::connect,
                    )
                    if (menuUiState.isMenuVisible) {
                        Box(
                            modifier = Modifier
                                .fillMaxSize()
                                .background(Color.Black.copy(alpha = 0.18f)),
                        )
                        Box(
                            modifier = Modifier
                                .align(Alignment.CenterEnd)
                                .padding(end = 28.dp, bottom = 18.dp),
                        ) {
                            menuOverlayContent(Modifier.width(380.dp))
                        }
                    }
                }
            }
            SharedTopStatusPill(
                uiState = uiState,
                menuUiState = menuUiState,
                captureUiState = captureShellUiState,
                overlayUiState = overlayUiState,
                frameUiState = viewModel.frameUiState,
                showModeIndicator = uiState.hasLiveFrame,
                modifier = Modifier
                    .align(Alignment.TopCenter)
                    .padding(top = 18.dp),
            )
            SharedMenuHandle(
                menuVisible = menuUiState.isMenuVisible,
                visible = !bootSequenceUiState.visible,
                onToggleMenu = viewModel::toggleMenuVisibility,
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(top = 18.dp, start = 24.dp),
            )
            RecordingIndicatorBadge(
                captureUiState = captureShellUiState,
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(top = 18.dp, end = 24.dp),
            )
            BootSequenceOverlay(
                bootSequenceUiState = bootSequenceUiState,
                modifier = Modifier.fillMaxSize(),
            )
        }
    }
}

@Composable
private fun HeadsetFullscreenStereoSurfaceScreen(
    uiState: NevexXrUiState,
    overlayUiState: OverlayUiState,
    headsetControlUiState: HeadsetControlUiState,
    leftEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    rightEyeUiState: StateFlow<NevexEyeBitmapUiState>,
) {
    val surfaceRenderer = remember { HeadsetStereoSurfaceRenderer() }
    val latestUiState = rememberUpdatedState(uiState)
    val latestOverlayUiState = rememberUpdatedState(overlayUiState)
    val latestHeadsetControlUiState = rememberUpdatedState(headsetControlUiState)

    LaunchedEffect(Unit) {
        Log.i(
            UI_LOG_TAG,
            "Headset fullscreen stereo surface screen composed " +
                "presentationStyle=single_stereo_xr_surface " +
                "paneClipping=false layoutSeparatedEyes=false " +
                "surfaceSize=${HeadsetImmersiveStereoSurfaceWidth.value}x${HeadsetImmersiveStereoSurfaceHeight.value}",
        )
    }

    DisposableEffect(surfaceRenderer) {
        val rendererId = System.identityHashCode(surfaceRenderer)
        Log.i(UI_LOG_TAG, "XR STEREO SURFACE renderer_created rendererId=$rendererId")
        onDispose {
            Log.i(UI_LOG_TAG, "XR STEREO SURFACE renderer_destroyed rendererId=$rendererId")
            surfaceRenderer.release()
        }
    }

    LaunchedEffect(surfaceRenderer, leftEyeUiState, rightEyeUiState) {
        combine(
            leftEyeUiState,
            rightEyeUiState,
            snapshotFlow {
                HeadsetStereoRenderConfig(
                    sourceEye = latestUiState.value.monocularSourceEye?.lowercase(Locale.US) ?: "right",
                    monocularPresentationActive = latestUiState.value.monocularPresentationActive,
                    monocularDisplayMode = latestUiState.value.monocularDisplayMode,
                    edgeMode = latestHeadsetControlUiState.value.activeMode == HeadsetControlMode.EdgeDetect,
                    hideVisibleFeed = latestOverlayUiState.value.hideVisibleFeed,
                )
            }.distinctUntilChanged(),
        ) { leftEyeState, rightEyeState, renderConfig ->
            Triple(leftEyeState, rightEyeState, renderConfig)
        }.collectLatest { (leftEyeState, rightEyeState, renderConfig) ->
            val currentUiState = latestUiState.value
            surfaceRenderer.submitFrame(
                frame = HeadsetStereoSurfaceFrame(
                    frameId = leftEyeState.frameId ?: rightEyeState.frameId,
                    leftBitmap = effectiveEyeBitmap(
                        eye = StereoEyePanel.Left,
                        uiState = currentUiState,
                        eyeState = leftEyeState,
                        leftEyeState = leftEyeState,
                        rightEyeState = rightEyeState,
                    ),
                    rightBitmap = effectiveEyeBitmap(
                        eye = StereoEyePanel.Right,
                        uiState = currentUiState,
                        eyeState = rightEyeState,
                        leftEyeState = leftEyeState,
                        rightEyeState = rightEyeState,
                    ),
                    leftSyntheticProfile = resolveMonocularSyntheticRenderProfile(
                        uiState = currentUiState,
                        eye = StereoEyePanel.Left,
                    ),
                    rightSyntheticProfile = resolveMonocularSyntheticRenderProfile(
                        uiState = currentUiState,
                        eye = StereoEyePanel.Right,
                    ),
                    sourceEye = renderConfig.sourceEye,
                    edgeMode = renderConfig.edgeMode,
                    hideVisibleFeed = renderConfig.hideVisibleFeed,
                    generation = surfaceRenderer.nextGeneration(),
                ),
            )
        }
    }

    Subspace {
        SpatialExternalSurface(
            stereoMode = StereoMode.SideBySide,
            modifier = SubspaceModifier
                .subspaceWidth(HeadsetImmersiveStereoSurfaceWidth)
                .subspaceHeight(HeadsetImmersiveStereoSurfaceHeight),
        ) {
            HeadsetStereoExternalSurfaceRenderer(
                surfaceRenderer = surfaceRenderer,
            )
        }
    }
}

@Composable
@SubspaceComposable
private fun SpatialExternalSurfaceScope.HeadsetStereoExternalSurfaceRenderer(
    surfaceRenderer: HeadsetStereoSurfaceRenderer,
) {
    onSurfaceCreated { surface ->
        surfaceRenderer.attachSurface(surface)
    }
    onSurfaceDestroyed { surface ->
        surfaceRenderer.detachSurface(surface)
    }
}

@Composable
private fun FullscreenComposeEyePane(
    eye: StereoEyePanel,
    uiState: NevexXrUiState,
    eyeUiState: StateFlow<NevexEyeBitmapUiState>,
    leftEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    rightEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    overlayUiState: OverlayUiState,
    headsetControlUiState: HeadsetControlUiState,
    presenterAttachGeneration: Long,
    minimumVisibleReceivedAtElapsedNanos: Long,
    modifier: Modifier = Modifier,
) {
    val eyeState by eyeUiState.collectAsState()
    val leftEyeState by leftEyeUiState.collectAsState()
    val rightEyeState by rightEyeUiState.collectAsState()
    val effectiveBitmap = effectiveEyeBitmap(
        eye = eye,
        uiState = uiState,
        eyeState = eyeState,
        leftEyeState = leftEyeState,
        rightEyeState = rightEyeState,
    )
    val frameReceivedAtElapsedNanos = eyeState.receivedAtElapsedNanos
    val frameEligibleForCurrentAttach = frameReceivedAtElapsedNanos != null &&
        frameReceivedAtElapsedNanos >= minimumVisibleReceivedAtElapsedNanos
    val bitmap = effectiveBitmap.takeIf { frameEligibleForCurrentAttach }
    val visibleFrameId = eyeState.frameId.takeIf { frameEligibleForCurrentAttach }
    val visibleFrameFreshnessToken = when {
        !frameEligibleForCurrentAttach -> null
        eyeState.frameStatePublishedAtElapsedNanos != null -> eyeState.frameStatePublishedAtElapsedNanos
        eyeState.receivedAtElapsedNanos != null -> eyeState.receivedAtElapsedNanos
        else -> eyeState.frameId
    }
    val visibleBitmapIdentityHash = bitmap?.let(System::identityHashCode).takeIf { frameEligibleForCurrentAttach }
    val syntheticProfile = resolveMonocularSyntheticRenderProfile(
        uiState = uiState,
        eye = eye,
    )
    val edgeDetectActive = headsetControlUiState.activeMode == HeadsetControlMode.EdgeDetect
    val useLocalEdgeRendererFallback = edgeDetectActive && ENABLE_LOCAL_XR_EDGE_RENDERER_FALLBACK
    var swapTraceCount by remember { mutableStateOf(0L) }
    var presentedTraceCount by remember { mutableStateOf(0L) }
    var skippedTraceCount by remember { mutableStateOf(0L) }
    val lastLoggedFinalRotatedDrawFrameId = remember(eye) { AtomicLong(-1L) }
    var firstPresentedAttachToken by remember { mutableStateOf<String?>(null) }
    var presentedFrameId by remember { mutableStateOf<Long?>(null) }
    var presentedFrameFreshnessToken by remember { mutableStateOf<Long?>(null) }
    var presentedBitmapIdentityHash by remember { mutableStateOf<Int?>(null) }
    var presentedBitmap by remember { mutableStateOf<Bitmap?>(null) }
    val fullscreenBitmapPaint = remember(eye) {
        Paint(Paint.FILTER_BITMAP_FLAG).apply {
            isFilterBitmap = true
            isDither = true
        }
    }
    val fullscreenSourceRect = remember(eye) { Rect() }
    val fullscreenDrawBounds = remember(eye) { RectF() }
    val paneTag = remember(eye) { "${eye.title.lowercase(Locale.US).replace(' ', '-')}-fullscreen-pane" }
    val placeholderColor = if (eye == StereoEyePanel.Left) {
        Color(0xFF173EA8)
    } else {
        Color(0xFF8A2E00)
    }

    LaunchedEffect(eye) {
        Log.i(UI_LOG_TAG, "${eye.title} fullscreen compose pane active")
    }

    LaunchedEffect(
        eye,
        uiState.monocularPresentationActive,
        uiState.monocularDisplayMode,
        uiState.monocularSourceEye,
        syntheticProfile,
    ) {
        val sourceEye = uiState.monocularSourceEye?.lowercase(Locale.US) ?: "right"
        val helperEye = when (sourceEye) {
            "left" -> StereoEyePanel.Right
            else -> StereoEyePanel.Left
        }
        val renderVariant = when {
            syntheticProfile != null -> "synthetic_helper"
            uiState.monocularPresentationActive && eye == helperEye -> "mirrored_helper"
            uiState.monocularPresentationActive -> "truthful_source"
            else -> "stereo_native"
        }
        val horizontalBias = when (eye) {
            StereoEyePanel.Left -> HeadsetImmersiveLeftImageBias
            StereoEyePanel.Right -> HeadsetImmersiveRightImageBias
        }
        Log.i(
            UI_LOG_TAG,
            "${eye.title} XR EYE PATH renderVariant=$renderVariant " +
                "sourceEye=$sourceEye helperEye=${helperEye.title} " +
                "monocularActive=${uiState.monocularPresentationActive} " +
                "displayMode=${uiState.monocularDisplayMode.name} " +
                "paneClipping=false " +
                "legacyViewportWidthFraction=$HeadsetImmersiveEyeViewportWidthFraction " +
                "centerShiftFraction=${HeadsetImmersiveEyeCenterShiftFraction.traceFormat()} " +
                "horizontalBiasDp=${horizontalBias.value} " +
                "imageScale=$HeadsetImmersiveImageScale " +
                "syntheticOverscan=${syntheticProfile?.overscanScale ?: 1f}",
        )
    }

    LaunchedEffect(presenterAttachGeneration, eyeState.streamGeneration) {
        swapTraceCount = 0L
        presentedTraceCount = 0L
        skippedTraceCount = 0L
        firstPresentedAttachToken = null
        presentedFrameId = null
        presentedFrameFreshnessToken = null
        presentedBitmapIdentityHash = null
        presentedBitmap = null
        if (eyeState.streamGeneration > 0L) {
            Log.i(
                UI_LOG_TAG,
                "${eye.title} XR presenter reset: attachGeneration=$presenterAttachGeneration " +
                    "streamGeneration=${eyeState.streamGeneration}",
            )
        }
    }

    LaunchedEffect(
        presenterAttachGeneration,
        eyeState.streamGeneration,
        eyeState.frameId,
        eyeState.bitmapIdentityHash,
        frameEligibleForCurrentAttach,
    ) {
        val frameId = eyeState.frameId ?: return@LaunchedEffect
        if (frameEligibleForCurrentAttach || eyeState.bitmap == null) {
            return@LaunchedEffect
        }
        val nextSkippedTraceCount = skippedTraceCount + 1L
        skippedTraceCount = nextSkippedTraceCount
        if (
            nextSkippedTraceCount != 1L &&
            nextSkippedTraceCount % EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES != 0L
        ) {
            return@LaunchedEffect
        }
        Log.i(
            UI_LOG_TAG,
            "${eye.title} XR FRAME SKIPPED reason=pre_attach_fence frameId=$frameId " +
                "attachGeneration=$presenterAttachGeneration " +
                "streamGeneration=${eyeState.streamGeneration} " +
                "skipCount=$nextSkippedTraceCount",
        )
    }

    LaunchedEffect(
        presenterAttachGeneration,
        eyeState.streamGeneration,
        visibleFrameId,
        visibleFrameFreshnessToken,
        visibleBitmapIdentityHash,
    ) {
        val frameId = visibleFrameId ?: return@LaunchedEffect
        val visibleBitmap = bitmap ?: return@LaunchedEffect
        val frameFreshnessToken = visibleFrameFreshnessToken ?: frameId
        val latestPresentedFrameFreshnessToken = presentedFrameFreshnessToken
        if (
            latestPresentedFrameFreshnessToken != null &&
            frameFreshnessToken <= latestPresentedFrameFreshnessToken
        ) {
            val nextSkippedTraceCount = skippedTraceCount + 1L
            skippedTraceCount = nextSkippedTraceCount
            if (
                nextSkippedTraceCount == 1L ||
                nextSkippedTraceCount % EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES == 0L
            ) {
                Log.i(
                    UI_LOG_TAG,
                    "${eye.title} XR FRAME SKIPPED reason=older_than_presented_token frameId=$frameId " +
                        "frameFreshnessToken=$frameFreshnessToken " +
                        "latestPresentedFreshnessToken=$latestPresentedFrameFreshnessToken " +
                        "latestPresentedFrameId=${presentedFrameId ?: -1L} " +
                        "streamGeneration=${eyeState.streamGeneration} " +
                        "skipCount=$nextSkippedTraceCount",
                )
            }
            return@LaunchedEffect
        }
        val latestPresentedFrameId = presentedFrameId
        val nonMonotonicFrameId = latestPresentedFrameId != null && frameId <= latestPresentedFrameId
        presentedBitmap = visibleBitmap
        presentedFrameId = frameId
        presentedFrameFreshnessToken = frameFreshnessToken
        presentedBitmapIdentityHash = visibleBitmapIdentityHash
        val contentProbe = bitmap?.let(::probeBitmapContent)
        val nextSwapTraceCount = swapTraceCount + 1L
        swapTraceCount = nextSwapTraceCount
        if (
            nextSwapTraceCount == 1L ||
            nextSwapTraceCount % EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES == 0L ||
            nonMonotonicFrameId
        ) {
            Log.i(
                UI_LOG_TAG,
                "${eye.title} XR FRAME SWAP forced frameId=$frameId " +
                    "attachGeneration=$presenterAttachGeneration " +
                    "streamGeneration=${eyeState.streamGeneration} " +
                    "frameFreshnessToken=$frameFreshnessToken " +
                    "latestPresentedFreshnessToken=${latestPresentedFrameFreshnessToken ?: -1L} " +
                    "nonMonotonicFrameId=$nonMonotonicFrameId " +
                    "swapCount=$nextSwapTraceCount " +
                    "bitmapId=${visibleBitmapIdentityHash ?: -1} " +
                    "bitmapSize=${bitmap?.width ?: -1}x${bitmap?.height ?: -1} " +
                    "bitmapConfig=${bitmap?.config ?: "null"} " +
                    "bitmapMutable=${bitmap?.isMutable ?: false} " +
                    "bitmapRecycled=${bitmap?.isRecycled ?: false} " +
                    "presentedBitmapSize=${presentedBitmap?.width ?: -1}x${presentedBitmap?.height ?: -1} " +
                    "content=${contentProbe?.summary ?: "none"}",
            )
        }
    }

    LaunchedEffect(
        presenterAttachGeneration,
        eyeState.streamGeneration,
        presentedFrameId,
        presentedFrameFreshnessToken,
        presentedBitmapIdentityHash,
    ) {
        val frameId = presentedFrameId ?: return@LaunchedEffect
        val frameFreshnessToken = presentedFrameFreshnessToken ?: frameId
        val attachToken = "$presenterAttachGeneration:${eyeState.streamGeneration}"
        withFrameNanos {
            if (firstPresentedAttachToken != attachToken) {
                firstPresentedAttachToken = attachToken
                Log.i(
                    UI_LOG_TAG,
                    "${eye.title} XR FIRST FRAME PRESENTED frameId=$frameId " +
                        "attachGeneration=$presenterAttachGeneration " +
                        "streamGeneration=${eyeState.streamGeneration}",
                )
            }
            val nextPresentedTraceCount = presentedTraceCount + 1L
            presentedTraceCount = nextPresentedTraceCount
            if (
                nextPresentedTraceCount == 1L ||
                nextPresentedTraceCount % EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES == 0L
            ) {
                Log.i(
                    UI_LOG_TAG,
                    "${eye.title} XR FRAME PRESENTED frameId=$frameId " +
                        "attachGeneration=$presenterAttachGeneration " +
                        "streamGeneration=${eyeState.streamGeneration} " +
                        "frameFreshnessToken=$frameFreshnessToken " +
                        "presentedCount=$nextPresentedTraceCount",
                )
            }
        }
    }

    key(presenterAttachGeneration, eyeState.streamGeneration) {
        Box(
            modifier = modifier
                .traceLayoutNode(paneTag)
                .traceFirstDraw(paneTag)
                .onGloballyPositioned { coordinates ->
                    val panePosition = coordinates.positionInRoot()
                    Log.i(
                        UI_LOG_TAG,
                        "${eye.title} XR EYE LAYER GEOMETRY size=${coordinates.size.width}x${coordinates.size.height} " +
                            "position=${panePosition.x.traceFormat()},${panePosition.y.traceFormat()} " +
                            "paneClipping=false " +
                            "centerShiftFraction=${HeadsetImmersiveEyeCenterShiftFraction.traceFormat()}",
                    )
                }
        ) {
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .clipToBounds(),
            ) {
                if (presentedBitmap == null && !overlayUiState.hideVisibleFeed) {
                    ComposeCanvas(
                        modifier = Modifier
                            .fillMaxSize()
                            .traceLayoutNode("$paneTag-placeholder")
                            .traceFirstDraw("$paneTag-placeholder"),
                    ) {
                        drawRect(color = placeholderColor)
                    }
                } else if (!overlayUiState.hideVisibleFeed) {
                    if (useLocalEdgeRendererFallback) {
                        // EDGE MODE: backend-rendered on Jetson for live responsiveness.
                        // local XR edge renderer disabled for normal live path.
                        // Keep this fallback hook dormant for targeted debug use only.
                        VisibleEdgeDetectOverlay(
                            sourceBitmap = bitmap,
                            frameId = visibleFrameId,
                            threshold = headsetControlUiState.edgeThreshold,
                            modifier = Modifier
                                .immersiveHeadsetImageSurface(eye)
                                .traceLayoutNode("$paneTag-edge-image")
                                .traceFirstDraw("$paneTag-edge-image")
                                .rotate(FULLSCREEN_COMPOSE_IMAGE_ROTATION_DEGREES),
                        )
                    } else {
                        // EDGE MODE: backend-rendered on Jetson for live responsiveness.
                        // local XR edge renderer disabled for normal live path.
                        // The incoming live frame already reflects Jetson's selected display mode.
                        presentedBitmap?.let { liveBitmap ->
                            key(
                                presenterAttachGeneration,
                                eyeState.streamGeneration,
                                presentedFrameId,
                                presentedFrameFreshnessToken,
                                presentedBitmapIdentityHash,
                            ) {
                                if (syntheticProfile == null) {
                                    ComposeCanvas(
                                        modifier = Modifier
                                            .immersiveHeadsetImageSurface(eye)
                                            .traceLayoutNode("$paneTag-image")
                                            .traceFirstDraw("$paneTag-image"),
                                    ) {
                                        val centerOffsetX = resolveHeadsetEyeCenterOffsetX(
                                            eye = eye,
                                            canvasWidth = size.width,
                                        )
                                        val drawGeometry = resolveQuarterTurnDrawGeometry(
                                            bitmapWidth = liveBitmap.width,
                                            bitmapHeight = liveBitmap.height,
                                            canvasWidth = size.width.roundToInt(),
                                            canvasHeight = size.height.roundToInt(),
                                            rotationDegrees = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
                                            centerOffsetX = centerOffsetX,
                                        )
                                        maybeLogFinalRotatedHeadsetDraw(
                                            eye = eye,
                                            frameId = visibleFrameId,
                                            sourceEye = uiState.monocularSourceEye,
                                            drawVariant = "fullscreen-native-final",
                                            bitmap = liveBitmap,
                                            canvasSize = size,
                                            drawGeometry = drawGeometry,
                                            rotationDegrees = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
                                            synthetic = false,
                                            edgeMode = edgeDetectActive,
                                            lastLoggedFrameId = lastLoggedFinalRotatedDrawFrameId,
                                        )
                                        drawFullscreenHeadsetComposeBitmap(
                                            bitmap = liveBitmap,
                                            drawGeometry = drawGeometry,
                                            rotationDegrees = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
                                            drawBounds = fullscreenDrawBounds,
                                            paint = fullscreenBitmapPaint,
                                        )
                                    }
                                } else {
                                    ComposeCanvas(
                                        modifier = Modifier
                                            .immersiveHeadsetImageSurface(eye)
                                            .traceLayoutNode("$paneTag-synthetic")
                                            .traceFirstDraw("$paneTag-synthetic"),
                                    ) {
                                        val centerOffsetX = resolveHeadsetEyeCenterOffsetX(
                                            eye = eye,
                                            canvasWidth = size.width,
                                        )
                                        val drawGeometry = resolveQuarterTurnDrawGeometry(
                                            bitmapWidth = liveBitmap.width,
                                            bitmapHeight = liveBitmap.height,
                                            canvasWidth = size.width.roundToInt(),
                                            canvasHeight = size.height.roundToInt(),
                                            rotationDegrees = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
                                            overscanScale = syntheticProfile.overscanScale,
                                            centerOffsetX = centerOffsetX,
                                        )
                                        maybeLogFinalRotatedHeadsetDraw(
                                            eye = eye,
                                            frameId = visibleFrameId,
                                            sourceEye = uiState.monocularSourceEye,
                                            drawVariant = "synthetic-native-final",
                                            bitmap = liveBitmap,
                                            canvasSize = size,
                                            drawGeometry = drawGeometry,
                                            rotationDegrees = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
                                            synthetic = true,
                                            edgeMode = edgeDetectActive,
                                            lastLoggedFrameId = lastLoggedFinalRotatedDrawFrameId,
                                        )
                                        drawMonocularSyntheticHeadsetBitmap(
                                            bitmap = liveBitmap,
                                            drawGeometry = drawGeometry,
                                            profile = syntheticProfile,
                                            rotationDegrees = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
                                            sourceRect = fullscreenSourceRect,
                                            drawBounds = fullscreenDrawBounds,
                                            paint = fullscreenBitmapPaint,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
                // Thermal visuals intentionally remain local for now. If thermal later moves to a
                // backend-authoritative path, update this overlay layer rather than the live image.
                LiveViewOverlayLayer(
                    overlayUiState = overlayUiState,
                    showThermalHud = false,
                    showThermalPreviewBadge = false,
                    modifier = Modifier.fillMaxSize(),
                )
            }
        }
    }
}

private fun Modifier.immersiveHeadsetImageSurface(
    eye: StereoEyePanel,
): Modifier {
    val horizontalBias = when (eye) {
        StereoEyePanel.Left -> HeadsetImmersiveLeftImageBias
        StereoEyePanel.Right -> HeadsetImmersiveRightImageBias
    }
    return this
        .fillMaxSize()
        .offset(
            x = horizontalBias,
            y = HeadsetImmersiveVerticalBias,
        )
        .scale(HeadsetImmersiveImageScale)
}

private fun resolvePresentationTarget(
    session: Session?,
): StereoPresentationTarget {
    return if (session != null) {
        StereoPresentationTarget.SpatialPanels
    } else {
        StereoPresentationTarget.Fallback2DPreview
    }
}

private fun shouldUseHeadsetFullscreenComposePath(
    session: Session?,
): Boolean {
    return session != null && FORCE_FULLSCREEN_HEADSET_COMPOSE_PATH && !isProbablyEmulatorRuntime()
}

private fun isProbablyEmulatorRuntime(): Boolean {
    return Build.FINGERPRINT.contains("generic", ignoreCase = true) ||
        Build.MODEL.contains("sdk", ignoreCase = true) ||
        Build.MODEL.contains("emulator", ignoreCase = true) ||
        Build.PRODUCT.contains("emulator", ignoreCase = true)
}

@Composable
private fun StereoFallbackScreen(
    uiState: NevexXrUiState,
    menuUiState: NevexMenuUiState,
    overlayUiState: OverlayUiState,
    frameUiState: StateFlow<NevexFrameUiState>,
    leftEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    rightEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    presentationTarget: StereoPresentationTarget,
    menuOverlayContent: @Composable (Modifier) -> Unit,
    onDisconnect: () -> Unit,
    onToggleMenu: () -> Unit,
    onToggleDiagnostics: () -> Unit,
    onTogglePerformanceInstrumentation: () -> Unit,
    onCyclePresenterExperimentMode: () -> Unit,
    onEyePresenterFrameReceived: (StereoEyePresenterReceiveEvent) -> Unit,
    onFramePresented: (StereoEyeFramePresentedEvent) -> Unit,
) {
    LaunchedEffect(Unit) {
        Log.i(UI_LOG_TAG, "StereoFallbackScreen composed")
    }
    Box(
        modifier = Modifier.fillMaxSize(),
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                StatusPill(
                    title = uiState.lifecycleText,
                    subtitle = "2D fallback live view | ${buildLiveModeLabel(uiState)}",
                    accentColor = liveViewStatusAccentColor(uiState),
                    modifier = Modifier.width(280.dp),
                )
                OutlinedButton(onClick = onToggleMenu) {
                    Text(if (menuUiState.isMenuVisible) "Close Menu" else "Menu")
                }
                OutlinedButton(onClick = onToggleDiagnostics) {
                    Text(if (uiState.diagnosticsVisible) "Hide HUD" else "HUD")
                }
                OutlinedButton(onClick = onTogglePerformanceInstrumentation) {
                    Text(if (uiState.performanceInstrumentationEnabled) "Perf on" else "Perf")
                }
                OutlinedButton(onClick = onCyclePresenterExperimentMode) {
                    Text("Mode ${uiState.presenterExperimentMode.shortLabel}")
                }
                TextButton(onClick = onDisconnect) {
                    Text(text = "Disconnect", color = NevexTextPrimary)
                }
            }

            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f),
                horizontalArrangement = Arrangement.spacedBy(16.dp),
            ) {
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxHeight(),
                ) {
                    EyeSurface(
                        eye = StereoEyePanel.Left,
                        uiState = uiState,
                        frameUiState = frameUiState,
                        eyeUiState = leftEyeUiState,
                        leftEyeUiState = leftEyeUiState,
                        rightEyeUiState = rightEyeUiState,
                        overlayUiState = overlayUiState,
                        presentationTarget = presentationTarget,
                        showControls = false,
                        menuVisible = menuUiState.isMenuVisible,
                        showThermalHud = !shouldSuppressThermalHud(menuUiState.currentMenu),
                        onDisconnect = onDisconnect,
                        onToggleMenu = onToggleMenu,
                        onToggleDiagnostics = onToggleDiagnostics,
                        onTogglePerformanceInstrumentation = onTogglePerformanceInstrumentation,
                        onCyclePresenterExperimentMode = onCyclePresenterExperimentMode,
                        onEyePresenterFrameReceived = onEyePresenterFrameReceived,
                        onFramePresented = onFramePresented,
                    )
                }

                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxHeight(),
                ) {
                    EyeSurface(
                        eye = StereoEyePanel.Right,
                        uiState = uiState,
                        frameUiState = frameUiState,
                        eyeUiState = rightEyeUiState,
                        leftEyeUiState = leftEyeUiState,
                        rightEyeUiState = rightEyeUiState,
                        overlayUiState = overlayUiState,
                        presentationTarget = presentationTarget,
                        showControls = false,
                        menuVisible = menuUiState.isMenuVisible,
                        showThermalHud = !shouldSuppressThermalHud(menuUiState.currentMenu),
                        onDisconnect = onDisconnect,
                        onToggleMenu = onToggleMenu,
                        onToggleDiagnostics = onToggleDiagnostics,
                        onTogglePerformanceInstrumentation = onTogglePerformanceInstrumentation,
                        onCyclePresenterExperimentMode = onCyclePresenterExperimentMode,
                        onEyePresenterFrameReceived = onEyePresenterFrameReceived,
                        onFramePresented = onFramePresented,
                    )
                }
            }
        }

        if (menuUiState.isMenuVisible) {
            Box(
                modifier = Modifier
                    .align(Alignment.CenterEnd)
                    .padding(end = 28.dp, bottom = 18.dp),
            ) {
                menuOverlayContent(Modifier.width(380.dp))
            }
        }
    }
}

@Composable
private fun ConnectScreen(
    uiState: NevexXrUiState,
    autoConnectEnabled: Boolean,
    onHostChanged: (String) -> Unit,
    onConnect: () -> Unit,
) {
    val focusManager = LocalFocusManager.current
    var showConnectionSettings by remember { mutableStateOf(false) }
    val showAcquisitionCard = autoConnectEnabled &&
        uiState.errorMessage == null &&
        !showConnectionSettings

    LaunchedEffect(Unit) {
        focusManager.clearFocus(force = true)
    }

    LaunchedEffect(uiState.errorMessage, autoConnectEnabled) {
        if (uiState.errorMessage != null || !autoConnectEnabled) {
            showConnectionSettings = true
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .padding(horizontal = 28.dp, vertical = 24.dp),
        contentAlignment = Alignment.Center,
    ) {
        Card(
            modifier = Modifier
                .fillMaxWidth()
                .width(680.dp),
            colors = CardDefaults.cardColors(
                containerColor = NevexPanelStrong.copy(alpha = 0.92f),
            ),
            border = BorderStroke(1.dp, NevexBorder),
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(28.dp),
                verticalArrangement = Arrangement.spacedBy(18.dp),
            ) {
                if (showAcquisitionCard) {
                    StatusPill(
                        title = if (uiState.connected) "ACQUIRING LIVE VIEW" else "CONNECTING TO SOURCE",
                        subtitle = if (uiState.connected) {
                            "Stereo link open. Awaiting the first live frame."
                        } else {
                            uiState.lifecycleText
                        },
                        accentColor = if (uiState.connected) NevexSuccess else NevexAccent,
                        modifier = Modifier.width(280.dp),
                    )

                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            text = "NEVEX XR Live View",
                            style = MaterialTheme.typography.headlineMedium,
                            color = NevexTextPrimary,
                            fontWeight = FontWeight.SemiBold,
                        )
                        Text(
                            text = "Normal startup is using the last known Jetson host and will enter the immersive binocular view as soon as live imagery is flowing.",
                            style = MaterialTheme.typography.bodyLarge,
                            color = NevexTextSecondary,
                        )
                    }

                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text(
                            text = "SOURCE",
                            style = MaterialTheme.typography.labelLarge,
                            color = NevexTextSecondary,
                        )
                        Text(
                            text = uiState.endpointUrl,
                            style = MaterialTheme.typography.bodyLarge,
                            color = NevexTextPrimary,
                        )
                    }

                    OutlinedButton(
                        onClick = { showConnectionSettings = true },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(text = "Connection Settings")
                    }
                } else {
                    StatusPill(
                        title = if (uiState.errorMessage == null) "Connection Setup" else "Connection issue",
                        subtitle = if (uiState.errorMessage == null) uiState.lifecycleText else uiState.errorMessage,
                        accentColor = if (uiState.errorMessage == null) NevexAccent else NevexDanger,
                        modifier = Modifier.width(260.dp),
                    )

                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            text = "Connect to NEVEX XR",
                            style = MaterialTheme.typography.headlineMedium,
                            color = NevexTextPrimary,
                            fontWeight = FontWeight.SemiBold,
                        )
                        Text(
                            text = "Adjust the Jetson source only when needed. The product default is to drive straight toward the live binocular view.",
                            style = MaterialTheme.typography.bodyLarge,
                            color = NevexTextSecondary,
                        )
                    }

                    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text(
                            text = "Jetson host",
                            style = MaterialTheme.typography.labelLarge,
                            color = NevexTextSecondary,
                        )
                        OutlinedTextField(
                            value = uiState.endpointHost,
                            onValueChange = onHostChanged,
                            modifier = Modifier.fillMaxWidth(),
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                            textStyle = MaterialTheme.typography.bodyLarge.copy(color = NevexTextPrimary),
                            placeholder = {
                                Text(
                                    text = "192.168.1.56",
                                    color = NevexTextSecondary.copy(alpha = 0.6f),
                                )
                            },
                            colors = OutlinedTextFieldDefaults.colors(
                                focusedContainerColor = NevexPanel.copy(alpha = 0.72f),
                                unfocusedContainerColor = NevexPanel.copy(alpha = 0.56f),
                                focusedBorderColor = NevexAccent,
                                unfocusedBorderColor = NevexBorder,
                                focusedTextColor = NevexTextPrimary,
                                unfocusedTextColor = NevexTextPrimary,
                                focusedPlaceholderColor = NevexTextSecondary,
                                unfocusedPlaceholderColor = NevexTextSecondary,
                                cursorColor = NevexAccent,
                            ),
                        )
                        Text(
                            text = uiState.endpointUrl,
                            style = MaterialTheme.typography.bodyMedium,
                            color = NevexTextSecondary,
                        )
                    }

                    Button(
                        onClick = onConnect,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(text = "Enter immersive live view")
                    }

                    if (autoConnectEnabled && uiState.errorMessage == null) {
                        TextButton(
                            onClick = {
                                focusManager.clearFocus(force = true)
                                showConnectionSettings = false
                            },
                            modifier = Modifier.align(Alignment.End),
                        ) {
                            Text(text = "Hide Settings")
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun StereoLiveSpace(
    uiState: NevexXrUiState,
    menuUiState: NevexMenuUiState,
    captureUiState: CaptureShellUiState,
    overlayUiState: OverlayUiState,
    frameUiState: StateFlow<NevexFrameUiState>,
    leftEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    rightEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    presentationTarget: StereoPresentationTarget,
    menuOverlayContent: @Composable (Modifier) -> Unit,
    onDisconnect: () -> Unit,
    onToggleMenu: () -> Unit,
    onToggleDiagnostics: () -> Unit,
    onTogglePerformanceInstrumentation: () -> Unit,
    onCyclePresenterExperimentMode: () -> Unit,
    onEyePresenterFrameReceived: (StereoEyePresenterReceiveEvent) -> Unit,
    onFramePresented: (StereoEyeFramePresentedEvent) -> Unit,
) {
    val showPersistentLiveChrome = uiState.diagnosticsVisible || !uiState.isHealthy
    val showThermalHud = showPersistentLiveChrome && !shouldSuppressThermalHud(menuUiState.currentMenu)
    LaunchedEffect(Unit) {
        Log.i(UI_LOG_TAG, "StereoLiveSpace composed")
    }
    Subspace {
        SpatialRow {
            SpatialPanel(
                modifier = SubspaceModifier
                    .subspaceWidth(StereoBinocularPanelWidth)
                    .subspaceHeight(StereoBinocularPanelHeight),
                dragPolicy = MovePolicy(),
                resizePolicy = ResizePolicy(),
            ) {
                LaunchedEffect(Unit) {
                    Log.i(UI_LOG_TAG, "StereoLiveSpace spatial panel content composed")
                }
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .traceLayoutNode("spatial-panel-root")
                        .traceFirstDraw("spatial-panel-root")
                        .clip(MaterialTheme.shapes.extraLarge)
                        .background(NevexPanelStrong.copy(alpha = 0.56f))
                        .border(1.dp, NevexBorder, MaterialTheme.shapes.extraLarge)
                        .pointerInput(menuUiState.isMenuVisible) {
                        detectTapGestures(
                            onLongPress = { onToggleMenu() },
                        )
                    },
                ) {
                    Row(
                        modifier = Modifier
                            .fillMaxSize()
                            .padding(StereoBinocularFramePadding),
                        horizontalArrangement = Arrangement.spacedBy(StereoBinocularEyeSpacing),
                    ) {
                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .fillMaxHeight()
                                .traceLayoutNode("left-eye-host")
                                .traceFirstDraw("left-eye-host"),
                        ) {
                            EyeSurface(
                                eye = StereoEyePanel.Left,
                                uiState = uiState,
                                frameUiState = frameUiState,
                                eyeUiState = leftEyeUiState,
                                leftEyeUiState = leftEyeUiState,
                                rightEyeUiState = rightEyeUiState,
                                overlayUiState = overlayUiState,
                                presentationTarget = presentationTarget,
                                showControls = false,
                                menuVisible = menuUiState.isMenuVisible,
                                showThermalHud = showThermalHud,
                                onDisconnect = onDisconnect,
                                onToggleMenu = onToggleMenu,
                                onToggleDiagnostics = onToggleDiagnostics,
                                onTogglePerformanceInstrumentation = onTogglePerformanceInstrumentation,
                                onCyclePresenterExperimentMode = onCyclePresenterExperimentMode,
                                onEyePresenterFrameReceived = onEyePresenterFrameReceived,
                                onFramePresented = onFramePresented,
                            )
                        }
                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .fillMaxHeight()
                                .traceLayoutNode("right-eye-host")
                                .traceFirstDraw("right-eye-host"),
                        ) {
                            EyeSurface(
                                eye = StereoEyePanel.Right,
                                uiState = uiState,
                                frameUiState = frameUiState,
                                eyeUiState = rightEyeUiState,
                                leftEyeUiState = leftEyeUiState,
                                rightEyeUiState = rightEyeUiState,
                                overlayUiState = overlayUiState,
                                presentationTarget = presentationTarget,
                                showControls = false,
                                menuVisible = menuUiState.isMenuVisible,
                                showThermalHud = showThermalHud,
                                onDisconnect = onDisconnect,
                                onToggleMenu = onToggleMenu,
                                onToggleDiagnostics = onToggleDiagnostics,
                                onTogglePerformanceInstrumentation = onTogglePerformanceInstrumentation,
                                onCyclePresenterExperimentMode = onCyclePresenterExperimentMode,
                                onEyePresenterFrameReceived = onEyePresenterFrameReceived,
                                onFramePresented = onFramePresented,
                            )
                        }
                    }
                    StereoSharedControls(
                        uiState = uiState,
                        menuVisible = menuUiState.isMenuVisible,
                        visible = showPersistentLiveChrome,
                        onDisconnect = onDisconnect,
                        onToggleMenu = onToggleMenu,
                        onToggleDiagnostics = onToggleDiagnostics,
                        onTogglePerformanceInstrumentation = onTogglePerformanceInstrumentation,
                        onCyclePresenterExperimentMode = onCyclePresenterExperimentMode,
                        modifier = Modifier
                            .align(Alignment.TopEnd)
                            .padding(18.dp),
                    )
                    if (menuUiState.isMenuVisible) {
                        Box(
                            modifier = Modifier
                                .fillMaxSize()
                                .background(Color.Black.copy(alpha = 0.18f))
                                .pointerInput(Unit) {
                                    detectTapGestures(onTap = { onToggleMenu() })
                                },
                        )
                        Box(
                            modifier = Modifier
                                .align(Alignment.CenterEnd)
                                .padding(end = 24.dp)
                                .width(StereoOverlayMenuWidth)
                                .fillMaxHeight(0.92f),
                        ) {
                            menuOverlayContent(Modifier.fillMaxWidth())
                        }
                    }
                    LiveCaptureFeedbackOverlay(
                        captureUiState = captureUiState,
                        modifier = Modifier
                            .matchParentSize()
                            .padding(horizontal = 20.dp, vertical = 18.dp),
                    )
                }
            }
        }
    }
}

@Composable
private fun LiveCaptureFeedbackOverlay(
    captureUiState: CaptureShellUiState,
    modifier: Modifier = Modifier,
) {
    Box(modifier = modifier) {
        AnimatedVisibility(
            visible = captureUiState.feedback != null,
            enter = fadeIn(),
            exit = fadeOut(),
            modifier = Modifier.align(Alignment.TopCenter),
        ) {
            captureUiState.feedback?.let { feedback ->
                CaptureFeedbackPill(feedback = feedback)
            }
        }
        RecordingIndicatorBadge(
            captureUiState = captureUiState,
            modifier = Modifier.align(Alignment.TopEnd),
        )
    }
}

@Composable
private fun StereoSharedControls(
    uiState: NevexXrUiState,
    menuVisible: Boolean,
    visible: Boolean,
    onDisconnect: () -> Unit,
    onToggleMenu: () -> Unit,
    onToggleDiagnostics: () -> Unit,
    onTogglePerformanceInstrumentation: () -> Unit,
    onCyclePresenterExperimentMode: () -> Unit,
    modifier: Modifier = Modifier,
) {
    if (!visible) {
        return
    }
    val overlayAlpha by animateFloatAsState(
        targetValue = if (uiState.isHealthy && !uiState.diagnosticsVisible) 0.48f else 1f,
        label = "stereoSharedControlsAlpha",
    )

    Row(
        modifier = modifier.alpha(overlayAlpha),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        OutlinedButton(onClick = onToggleMenu) {
            Text(if (menuVisible) "Close Menu" else "Menu")
        }
        OutlinedButton(onClick = onToggleDiagnostics) {
            Text(if (uiState.diagnosticsVisible) "Hide HUD" else "HUD")
        }
        OutlinedButton(onClick = onTogglePerformanceInstrumentation) {
            Text(if (uiState.performanceInstrumentationEnabled) "Perf on" else "Perf")
        }
        OutlinedButton(onClick = onCyclePresenterExperimentMode) {
            Text("Mode ${uiState.presenterExperimentMode.shortLabel}")
        }
        TextButton(onClick = onDisconnect) {
            Text(text = "Disconnect", color = NevexTextPrimary)
        }
    }
}

@Composable
private fun EyeSurface(
    eye: StereoEyePanel,
    uiState: NevexXrUiState,
    frameUiState: StateFlow<NevexFrameUiState>,
    eyeUiState: StateFlow<NevexEyeBitmapUiState>,
    leftEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    rightEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    overlayUiState: OverlayUiState,
    presentationTarget: StereoPresentationTarget,
    showControls: Boolean,
    menuVisible: Boolean,
    showThermalHud: Boolean,
    onDisconnect: () -> Unit,
    onToggleMenu: () -> Unit,
    onToggleDiagnostics: () -> Unit,
    onTogglePerformanceInstrumentation: () -> Unit,
    onCyclePresenterExperimentMode: () -> Unit,
    onEyePresenterFrameReceived: (StereoEyePresenterReceiveEvent) -> Unit,
    onFramePresented: (StereoEyeFramePresentedEvent) -> Unit,
) {
    val showPersistentLiveChrome = menuVisible || uiState.diagnosticsVisible || !uiState.isHealthy
    val overlayAlpha by animateFloatAsState(
        targetValue = if (showPersistentLiveChrome) 1f else 0f,
        label = "overlayAlpha",
    )

    LaunchedEffect(eye, presentationTarget) {
        Log.i(
            UI_LOG_TAG,
            "${eye.title} ${presentationTarget.toPanelLogLabel()} panel created",
        )
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .traceLayoutNode("${eye.title.lowercase(Locale.US).replace(' ', '-')}-surface-root")
            .traceFirstDraw("${eye.title.lowercase(Locale.US).replace(' ', '-')}-surface-root")
            .clip(MaterialTheme.shapes.large)
            .background(Color.Black)
            .border(1.dp, NevexBorder, MaterialTheme.shapes.large),
    ) {
        StereoEyeBitmap(
            eye = eye,
            uiState = uiState,
            eyeUiState = eyeUiState,
            leftEyeUiState = leftEyeUiState,
            rightEyeUiState = rightEyeUiState,
            presentationTarget = presentationTarget,
            experimentMode = uiState.presenterExperimentMode,
            instrumentationEnabled = uiState.performanceInstrumentationEnabled,
            onEyePresenterFrameReceived = onEyePresenterFrameReceived,
            onFramePresented = onFramePresented,
        )

        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(
                    Brush.verticalGradient(
                        colors = listOf(
                            Color.Black.copy(alpha = 0.34f),
                            Color.Transparent,
                            Color.Black.copy(alpha = 0.18f),
                        ),
                    ),
                ),
        )

        if (overlayUiState.hideVisibleFeed) {
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .background(Color.Black),
            )
        }

        LiveViewOverlayLayer(
            overlayUiState = overlayUiState,
            showThermalHud = showThermalHud,
            showThermalPreviewBadge = showPersistentLiveChrome,
            modifier = Modifier.fillMaxSize(),
        )

        if (showPersistentLiveChrome) {
            Column(
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(18.dp)
                    .alpha(overlayAlpha),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                StatusPill(
                    title = uiState.lifecycleText,
                    subtitle = "${eye.title} • ${buildLiveModeLabel(uiState)}",
                    accentColor = liveViewStatusAccentColor(uiState),
                )
                if (!uiState.isHealthy || uiState.diagnosticsVisible) {
                    DiagnosticsHud(
                        uiState = uiState,
                        frameUiState = frameUiState,
                        eye = eye,
                        eyeUiState = eyeUiState,
                        presentationTarget = presentationTarget,
                    )
                }
            }
        }

        if (showControls) {
            Row(
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(18.dp)
                    .alpha(overlayAlpha),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedButton(onClick = onToggleMenu) {
                    Text(if (menuVisible) "Close Menu" else "Menu")
                }
                OutlinedButton(onClick = onToggleDiagnostics) {
                    Text(if (uiState.diagnosticsVisible) "Hide HUD" else "HUD")
                }
                OutlinedButton(onClick = onTogglePerformanceInstrumentation) {
                    Text(if (uiState.performanceInstrumentationEnabled) "Perf on" else "Perf")
                }
                OutlinedButton(onClick = onCyclePresenterExperimentMode) {
                    Text("Mode ${uiState.presenterExperimentMode.shortLabel}")
                }
                TextButton(onClick = onDisconnect) {
                    Text(text = "Disconnect", color = NevexTextPrimary)
                }
            }
        }

        if (uiState.diagnosticsVisible) {
            Text(
                text = eye.title.uppercase(),
                modifier = Modifier
                    .align(Alignment.BottomStart)
                    .padding(18.dp)
                    .alpha(0.72f),
                style = MaterialTheme.typography.labelLarge,
                color = NevexTextSecondary,
                fontWeight = FontWeight.Medium,
            )
        }
    }
}

@Composable
private fun StereoEyeBitmap(
    eye: StereoEyePanel,
    uiState: NevexXrUiState,
    eyeUiState: StateFlow<NevexEyeBitmapUiState>,
    leftEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    rightEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    presentationTarget: StereoPresentationTarget,
    experimentMode: PresenterExperimentMode,
    instrumentationEnabled: Boolean,
    onEyePresenterFrameReceived: (StereoEyePresenterReceiveEvent) -> Unit,
    onFramePresented: (StereoEyeFramePresentedEvent) -> Unit,
) {
    if (presentationTarget == StereoPresentationTarget.SpatialPanels) {
        StereoEyeComposeBitmapPresenter(
            eye = eye,
            uiState = uiState,
            eyeUiState = eyeUiState,
            leftEyeUiState = leftEyeUiState,
            rightEyeUiState = rightEyeUiState,
            experimentMode = experimentMode,
            instrumentationEnabled = instrumentationEnabled,
            onEyePresenterFrameReceived = onEyePresenterFrameReceived,
            onFramePresented = onFramePresented,
        )
        return
    }
    val lifecycleOwner = LocalLifecycleOwner.current
    AndroidView(
        modifier = Modifier.fillMaxSize(),
        factory = { context ->
            StereoEyeSurfaceView(context).apply {
                bind(
                    eye = eye,
                    uiState = uiState,
                    eyeUiState = eyeUiState,
                    leftEyeUiState = leftEyeUiState,
                    rightEyeUiState = rightEyeUiState,
                    experimentMode = experimentMode,
                    lifecycleOwner = lifecycleOwner,
                    instrumentationEnabled = instrumentationEnabled,
                    onEyePresenterFrameReceived = onEyePresenterFrameReceived,
                    onFramePresented = onFramePresented,
                )
            }
        },
        update = { view ->
            view.bind(
                eye = eye,
                uiState = uiState,
                eyeUiState = eyeUiState,
                leftEyeUiState = leftEyeUiState,
                rightEyeUiState = rightEyeUiState,
                experimentMode = experimentMode,
                lifecycleOwner = lifecycleOwner,
                instrumentationEnabled = instrumentationEnabled,
                onEyePresenterFrameReceived = onEyePresenterFrameReceived,
                onFramePresented = onFramePresented,
            )
        },
    )
}

@Composable
private fun StereoEyeComposeBitmapPresenter(
    eye: StereoEyePanel,
    uiState: NevexXrUiState,
    eyeUiState: StateFlow<NevexEyeBitmapUiState>,
    leftEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    rightEyeUiState: StateFlow<NevexEyeBitmapUiState>,
    experimentMode: PresenterExperimentMode,
    instrumentationEnabled: Boolean,
    onEyePresenterFrameReceived: (StereoEyePresenterReceiveEvent) -> Unit,
    onFramePresented: (StereoEyeFramePresentedEvent) -> Unit,
) {
    val eyeState by eyeUiState.collectAsState()
    val leftEyeState by leftEyeUiState.collectAsState()
    val rightEyeState by rightEyeUiState.collectAsState()
    val bitmap = effectiveEyeBitmap(
        eye = eye,
        uiState = uiState,
        eyeState = eyeState,
        leftEyeState = leftEyeState,
        rightEyeState = rightEyeState,
    )
    val imageBitmap = remember(bitmap) {
        bitmap?.asImageBitmap()
    }
    var lastLoggedSubmittedFrameId by remember { mutableStateOf(-1L) }
    var lastLoggedPresentedFrameId by remember { mutableStateOf(-1L) }
    val canvasDrawLogged = remember(experimentMode, eye) { AtomicBoolean(false) }

    LaunchedEffect(eye) {
        Log.i(UI_LOG_TAG, "${eye.title} compose presenter active")
    }

    LaunchedEffect(
        eyeState.frameId,
        eyeState.bitmapIdentityHash,
        experimentMode,
        instrumentationEnabled,
    ) {
        val frameId = eyeState.frameId ?: return@LaunchedEffect
        val receivedAtElapsedNanos = eyeState.receivedAtElapsedNanos ?: return@LaunchedEffect
        val decodedAtElapsedNanos = eyeState.decodedAtElapsedNanos ?: return@LaunchedEffect
        val frameStatePublishedAtElapsedNanos = eyeState.frameStatePublishedAtElapsedNanos ?: return@LaunchedEffect
        val presenterReceivedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
        onEyePresenterFrameReceived(
            StereoEyePresenterReceiveEvent(
                eye = eye.eyeId,
                experimentMode = experimentMode,
                frameId = frameId,
                receivedAtElapsedNanos = receivedAtElapsedNanos,
                decodedAtElapsedNanos = decodedAtElapsedNanos,
                frameStatePublishedAtElapsedNanos = frameStatePublishedAtElapsedNanos,
                presenterReceivedAtElapsedNanos = presenterReceivedAtElapsedNanos,
                preDecodeQueueWaitNanos = eyeState.preDecodeQueueWaitNanos,
                decodeIdleGapNanos = eyeState.decodeIdleGapNanos,
                supersededPendingFrame = false,
            ),
        )
        if (
            lastLoggedSubmittedFrameId < 0L ||
            frameId - lastLoggedSubmittedFrameId >= EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES
        ) {
            lastLoggedSubmittedFrameId = frameId
            Log.i(
                UI_LOG_TAG,
                "${eye.title} compose presenter submit: frameId=$frameId mode=${experimentMode.wireValue} " +
                    "bitmapId=${eyeState.bitmapIdentityHash ?: -1} " +
                    "bitmapSize=${bitmap?.width ?: -1}x${bitmap?.height ?: -1}",
            )
        }

        withFrameNanos {
            val presentedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
            if (instrumentationEnabled) {
                onFramePresented(
                    StereoEyeFramePresentedEvent(
                        eye = eye.eyeId,
                        experimentMode = experimentMode,
                        frameId = frameId,
                        receivedAtElapsedNanos = receivedAtElapsedNanos,
                        decodedAtElapsedNanos = decodedAtElapsedNanos,
                        frameStatePublishedAtElapsedNanos = frameStatePublishedAtElapsedNanos,
                        presenterReceivedAtElapsedNanos = presenterReceivedAtElapsedNanos,
                        preDecodeQueueWaitNanos = eyeState.preDecodeQueueWaitNanos,
                        decodeIdleGapNanos = eyeState.decodeIdleGapNanos,
                        lockStartedAtElapsedNanos = presentedAtElapsedNanos,
                        lockCompletedAtElapsedNanos = presentedAtElapsedNanos,
                        unlockStartedAtElapsedNanos = presentedAtElapsedNanos,
                        unlockCompletedAtElapsedNanos = presentedAtElapsedNanos,
                        presentedAtElapsedNanos = presentedAtElapsedNanos,
                    ),
                )
            }
            if (
                lastLoggedPresentedFrameId < 0L ||
                frameId - lastLoggedPresentedFrameId >= EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES
            ) {
                lastLoggedPresentedFrameId = frameId
                Log.i(
                    UI_LOG_TAG,
                    "${eye.title} compose presenter draw: frameId=$frameId mode=${experimentMode.wireValue} " +
                        "bitmapId=${eyeState.bitmapIdentityHash ?: -1} " +
                        "bitmapSize=${bitmap?.width ?: -1}x${bitmap?.height ?: -1}",
                )
            }
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black),
    ) {
        when (experimentMode) {
            PresenterExperimentMode.NormalBitmap -> {
                val syntheticProfile = resolveMonocularSyntheticRenderProfile(
                    uiState = uiState,
                    eye = eye,
                )
                ComposeCanvas(
                    modifier = Modifier
                        .fillMaxSize()
                        .traceLayoutNode("${eye.title.lowercase(Locale.US).replace(' ', '-')}-compose-canvas")
                        .traceFirstDraw("${eye.title.lowercase(Locale.US).replace(' ', '-')}-compose-canvas"),
                ) {
                    maybeLogComposeCanvasDraw(
                        eye = eye,
                        mode = experimentMode,
                        drawSize = size,
                        logged = canvasDrawLogged,
                    )
                    drawRect(Color.Black)
                    imageBitmap?.let { liveImage ->
                        if (syntheticProfile == null) {
                            drawQuarterTurnComposeBitmap(liveImage)
                        } else {
                            drawMonocularSyntheticComposeBitmap(
                                bitmap = liveImage,
                                profile = syntheticProfile,
                            )
                        }
                    }
                }
            }

            PresenterExperimentMode.ClearOnly -> {
                ComposeCanvas(
                    modifier = Modifier
                        .fillMaxSize()
                        .traceLayoutNode("${eye.title.lowercase(Locale.US).replace(' ', '-')}-compose-clear")
                        .traceFirstDraw("${eye.title.lowercase(Locale.US).replace(' ', '-')}-compose-clear"),
                ) {
                    maybeLogComposeCanvasDraw(
                        eye = eye,
                        mode = experimentMode,
                        drawSize = size,
                        logged = canvasDrawLogged,
                    )
                    drawRect(Color.Black)
                }
            }

            PresenterExperimentMode.TestPattern -> {
                ComposeCanvas(
                    modifier = Modifier
                        .fillMaxSize()
                        .traceLayoutNode("${eye.title.lowercase(Locale.US).replace(' ', '-')}-compose-pattern")
                        .traceFirstDraw("${eye.title.lowercase(Locale.US).replace(' ', '-')}-compose-pattern"),
                ) {
                    maybeLogComposeCanvasDraw(
                        eye = eye,
                        mode = experimentMode,
                        drawSize = size,
                        logged = canvasDrawLogged,
                    )
                    drawComposeTestPattern()
                }
            }

            PresenterExperimentMode.PostOnly -> {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .background(Color.Black),
                )
            }
        }
    }
}

@Composable
private fun DiagnosticsHud(
    uiState: NevexXrUiState,
    frameUiState: StateFlow<NevexFrameUiState>,
    eye: StereoEyePanel,
    eyeUiState: StateFlow<NevexEyeBitmapUiState>,
    presentationTarget: StereoPresentationTarget,
) {
    val frameState by frameUiState.collectAsStateWithLifecycle()
    val eyeState by eyeUiState.collectAsStateWithLifecycle()

    Surface(
        color = NevexPanelStrong.copy(alpha = 0.78f),
        border = BorderStroke(1.dp, NevexBorder),
        shape = MaterialTheme.shapes.medium,
    ) {
        Column(
            modifier = Modifier
                .width(320.dp)
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                text = uiState.senderName ?: "Jetson live stream",
                style = MaterialTheme.typography.titleMedium,
                color = NevexTextPrimary,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            DiagnosticsLine("Eye panel", eye.title)
            DiagnosticsLine("Eye bitmap id", eyeState.bitmapIdentityHash?.toString() ?: "--")
            DiagnosticsLine("Peer bitmap id", eyeState.peerBitmapIdentityHash?.toString() ?: "--")
            DiagnosticsLine(
                "Independent eyes",
                if (eyeState.independentFrameData) "Yes" else "No",
            )
            DiagnosticsLine("Draw mode", uiState.presenterExperimentModeText)
            DiagnosticsLine("Presentation", presentationTarget.toDiagnosticsLabel())
            DiagnosticsLine("Frame layout", frameState.layoutHint.toDiagnosticsLabel())
            DiagnosticsLine("Lifecycle", uiState.lifecycleText)
            DiagnosticsLine("Status", uiState.statusText)
            DiagnosticsLine("Receive cadence", frameState.receiveFpsText)
            DiagnosticsLine("Last frame", frameState.lastFrameIdText)
            DiagnosticsLine("Last message", uiState.lastMessageTypeText)
            DiagnosticsLine("Frame payload", frameState.framePayloadSizeText)
            DiagnosticsLine("Source health", uiState.sourceHealthText)
            DiagnosticsLine("Decode", frameState.decodeTimeText)
            DiagnosticsLine("Bitmap handoff", frameState.bitmapUpdateTimeText)
            DiagnosticsLine("Bitmap reuse", frameState.bitmapReuseText)
            DiagnosticsLine("Presentation cadence", frameState.presentationFpsText)
            DiagnosticsLine("Presentation latency", frameState.presentationLatencyText)
            DiagnosticsLine("Receive to present", frameState.receiveToPresentationLatencyText)
            DiagnosticsLine("Dropped frames", frameState.droppedFramesText)
            DiagnosticsLine("Queue drops", frameState.queueDropsText)
            DiagnosticsLine("Lag frames", frameState.lagFramesText)
            DiagnosticsLine("Endpoint", uiState.endpointUrl)
        }
    }
}

@Composable
private fun DiagnosticsLine(
    label: String,
    value: String,
) {
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(
            text = label,
            style = MaterialTheme.typography.labelMedium,
            color = NevexTextSecondary.copy(alpha = 0.78f),
        )
        Text(
            text = value,
            style = MaterialTheme.typography.bodyMedium,
            color = NevexTextPrimary,
        )
    }
}

@Composable
private fun SharedTopStatusPill(
    uiState: NevexXrUiState,
    menuUiState: NevexMenuUiState,
    captureUiState: CaptureShellUiState,
    overlayUiState: OverlayUiState,
    frameUiState: StateFlow<NevexFrameUiState>,
    showModeIndicator: Boolean,
    modifier: Modifier = Modifier,
) {
    val frameState by frameUiState.collectAsStateWithLifecycle()
    var nowElapsedNanos by remember { mutableStateOf(SystemClock.elapsedRealtimeNanos()) }
    var hasSeenLiveFrames by remember { mutableStateOf(false) }
    var hasShownInitialConnectedPulse by remember { mutableStateOf(false) }
    var previousRawState by remember { mutableStateOf(StreamHealthPillState.Hidden) }
    var connectedPulseUntilElapsedMs by remember { mutableStateOf(0L) }

    LaunchedEffect(Unit) {
        while (true) {
            nowElapsedNanos = SystemClock.elapsedRealtimeNanos()
            delay(STREAM_HEALTH_PULSE_INTERVAL_MS)
        }
    }

    LaunchedEffect(frameState.receivedAtElapsedNanos, uiState.hasLiveFrame) {
        if (uiState.hasLiveFrame && frameState.receivedAtElapsedNanos != null) {
            hasSeenLiveFrames = true
            if (!hasShownInitialConnectedPulse) {
                connectedPulseUntilElapsedMs =
                    SystemClock.elapsedRealtime() + STREAM_HEALTH_CONNECTED_PULSE_MS
                hasShownInitialConnectedPulse = true
            }
        }
    }

    val rawHealthState = remember(
        uiState.lifecycle,
        uiState.lifecycleText,
        uiState.connected,
        uiState.hasLiveFrame,
        uiState.errorMessage,
        frameState.receivedAtElapsedNanos,
        hasSeenLiveFrames,
        nowElapsedNanos,
    ) {
        resolveStreamHealthPillState(
            uiState = uiState,
            frameUiState = frameState,
            nowElapsedNanos = nowElapsedNanos,
            hasSeenLiveFrames = hasSeenLiveFrames,
        )
    }

    LaunchedEffect(rawHealthState, hasSeenLiveFrames) {
        if (rawHealthState == StreamHealthPillState.Hidden &&
            previousRawState != StreamHealthPillState.Hidden &&
            hasSeenLiveFrames
        ) {
            connectedPulseUntilElapsedMs =
                SystemClock.elapsedRealtime() + STREAM_HEALTH_CONNECTED_PULSE_MS
        } else if (rawHealthState != StreamHealthPillState.Hidden) {
            connectedPulseUntilElapsedMs = 0L
        }
        previousRawState = rawHealthState
    }

    val activeHealthState = when {
        rawHealthState != StreamHealthPillState.Hidden -> rawHealthState
        connectedPulseUntilElapsedMs > (nowElapsedNanos / 1_000_000L) -> {
            StreamHealthPillState.Connected
        }
        else -> StreamHealthPillState.Hidden
    }

    if (!showModeIndicator &&
        activeHealthState == StreamHealthPillState.Hidden &&
        captureUiState.feedback == null
    ) {
        return
    }

    Box(modifier = modifier) {
        AnimatedVisibility(
            visible = showModeIndicator &&
                activeHealthState == StreamHealthPillState.Hidden &&
                captureUiState.feedback == null,
            enter = fadeIn(),
            exit = fadeOut(),
        ) {
            LiveModeIndicatorPill(
                uiState = uiState,
                overlayUiState = overlayUiState,
                menuUiState = menuUiState,
            )
        }

        AnimatedVisibility(
            visible = activeHealthState != StreamHealthPillState.Hidden,
            enter = fadeIn(),
            exit = fadeOut(),
        ) {
            StreamHealthIndicatorPill(state = activeHealthState)
        }

        AnimatedVisibility(
            visible = activeHealthState == StreamHealthPillState.Hidden &&
                captureUiState.feedback != null,
            enter = fadeIn(),
            exit = fadeOut(),
        ) {
            captureUiState.feedback?.let { feedback ->
                CaptureFeedbackPill(feedback = feedback)
            }
        }
    }
}

private enum class StreamHealthPillState {
    Hidden,
    Connecting,
    Reconnecting,
    NoFrames,
    ConnectionLost,
    Connected,
}

private fun resolveStreamHealthPillState(
    uiState: NevexXrUiState,
    frameUiState: NevexFrameUiState,
    nowElapsedNanos: Long,
    hasSeenLiveFrames: Boolean,
): StreamHealthPillState {
    val frameAgeNanos = frameUiState.receivedAtElapsedNanos?.let { timestamp ->
        (nowElapsedNanos - timestamp).coerceAtLeast(0L)
    }

    val awaitingFrames = uiState.connected && (
        uiState.lifecycle == JetsonLifecycle.WebSocketOpen ||
            uiState.lifecycle == JetsonLifecycle.AwaitingFirstFrame ||
            !uiState.hasLiveFrame
        )
    val streamStalled = uiState.connected &&
        uiState.hasLiveFrame &&
        frameAgeNanos != null &&
        frameAgeNanos > STREAM_HEALTH_STALE_THRESHOLD_NANOS

    return when {
        uiState.errorMessage != null || uiState.lifecycle == JetsonLifecycle.Error -> {
            if (hasSeenLiveFrames) {
                StreamHealthPillState.ConnectionLost
            } else {
                StreamHealthPillState.ConnectionLost
            }
        }
        uiState.lifecycleText.equals("Retry scheduled", ignoreCase = true) -> {
            StreamHealthPillState.Reconnecting
        }
        uiState.lifecycle == JetsonLifecycle.Connecting && hasSeenLiveFrames -> {
            StreamHealthPillState.Reconnecting
        }
        uiState.lifecycle == JetsonLifecycle.Connecting -> StreamHealthPillState.Connecting
        !uiState.connected && hasSeenLiveFrames && uiState.lifecycle == JetsonLifecycle.Disconnected -> {
            StreamHealthPillState.ConnectionLost
        }
        streamStalled -> StreamHealthPillState.NoFrames
        awaitingFrames && hasSeenLiveFrames -> StreamHealthPillState.Reconnecting
        awaitingFrames -> StreamHealthPillState.Connecting
        else -> StreamHealthPillState.Hidden
    }
}

@Composable
private fun SharedMenuHandle(
    menuVisible: Boolean,
    visible: Boolean,
    onToggleMenu: () -> Unit,
    modifier: Modifier = Modifier,
) {
    AnimatedVisibility(
        visible = visible,
        enter = fadeIn(),
        exit = fadeOut(),
        modifier = modifier,
    ) {
        Surface(
            modifier = Modifier.clickable(onClick = onToggleMenu),
            color = NevexPanelStrong.copy(alpha = 0.72f),
            border = BorderStroke(1.dp, NevexBorder.copy(alpha = 0.88f)),
            shape = CircleShape,
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Image(
                    painter = painterResource(
                        id = if (menuVisible) {
                            R.drawable.nevex_glyph_close
                        } else {
                            R.drawable.nevex_glyph_menu
                        },
                    ),
                    contentDescription = null,
                    modifier = Modifier.size(20.dp),
                )
                Text(
                    text = if (menuVisible) "CLOSE" else "MENU",
                    style = MaterialTheme.typography.labelMedium,
                    color = NevexTextPrimary,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }
    }
}

@Composable
private fun StreamHealthIndicatorPill(
    state: StreamHealthPillState,
    modifier: Modifier = Modifier,
) {
    val borderColor = when (state) {
        StreamHealthPillState.ConnectionLost -> NevexDanger.copy(alpha = 0.72f)
        StreamHealthPillState.Connected -> NevexSuccess.copy(alpha = 0.68f)
        StreamHealthPillState.Hidden -> NevexBorder.copy(alpha = 0.82f)
        else -> StreamHealthAmber.copy(alpha = 0.72f)
    }

    val text = when (state) {
        StreamHealthPillState.Connecting -> "CONNECTING..."
        StreamHealthPillState.Reconnecting -> "RECONNECTING..."
        StreamHealthPillState.NoFrames -> "NO FRAMES"
        StreamHealthPillState.ConnectionLost -> "CONNECTION LOST"
        StreamHealthPillState.Connected -> "CONNECTED"
        StreamHealthPillState.Hidden -> ""
    }

    Surface(
        modifier = modifier,
        color = NevexPanelStrong.copy(alpha = 0.72f),
        border = BorderStroke(1.dp, borderColor),
        shape = CircleShape,
    ) {
        Text(
            text = text,
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp),
            style = MaterialTheme.typography.labelLarge,
            color = NevexTextPrimary,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun CaptureFeedbackPill(
    feedback: CaptureFeedbackUiState,
    modifier: Modifier = Modifier,
) {
    val borderColor = when (feedback.tone) {
        CaptureFeedbackTone.Neutral -> NevexBorder.copy(alpha = 0.82f)
        CaptureFeedbackTone.Success -> NevexSuccess.copy(alpha = 0.68f)
        CaptureFeedbackTone.Recording -> NevexDanger.copy(alpha = 0.72f)
        CaptureFeedbackTone.Danger -> NevexDanger.copy(alpha = 0.76f)
    }

    Surface(
        modifier = modifier,
        color = NevexPanelStrong.copy(alpha = 0.72f),
        border = BorderStroke(1.dp, borderColor),
        shape = CircleShape,
    ) {
        Text(
            text = feedback.message,
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp),
            style = MaterialTheme.typography.labelLarge,
            color = NevexTextPrimary,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun RecordingIndicatorBadge(
    captureUiState: CaptureShellUiState,
    modifier: Modifier = Modifier,
) {
    AnimatedVisibility(
        visible = captureUiState.recordingActive,
        enter = fadeIn(),
        exit = fadeOut(),
        modifier = modifier,
    ) {
        Surface(
            color = NevexPanelStrong.copy(alpha = 0.76f),
            border = BorderStroke(1.dp, NevexDanger.copy(alpha = 0.74f)),
            shape = CircleShape,
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Box(
                    modifier = Modifier
                        .size(8.dp)
                        .clip(CircleShape)
                        .background(NevexDanger),
                )
                Text(
                    text = "REC",
                    style = MaterialTheme.typography.labelMedium,
                    color = NevexTextPrimary,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }
    }
}

@Composable
private fun LiveModeIndicatorPill(
    uiState: NevexXrUiState,
    overlayUiState: OverlayUiState,
    menuUiState: NevexMenuUiState,
    modifier: Modifier = Modifier,
) {
    val borderColor = if (overlayUiState.thermalMode == ThermalOverlayMode.Off) {
        NevexBorder.copy(alpha = 0.82f)
    } else {
        NevexAccent.copy(alpha = 0.52f)
    }

    Surface(
        modifier = modifier,
        color = NevexPanelStrong.copy(alpha = 0.64f),
        border = BorderStroke(1.dp, borderColor),
        shape = CircleShape,
    ) {
        Column(
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            Text(
                text = overlayUiState.liveModeIndicatorText(uiState),
                style = MaterialTheme.typography.labelLarge,
                color = NevexTextPrimary,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = menuUiState.liveValidationIndicatorText(),
                style = MaterialTheme.typography.labelSmall,
                color = NevexTextSecondary,
                fontWeight = FontWeight.Medium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

private fun OverlayUiState.liveModeIndicatorText(
    uiState: NevexXrUiState,
): String {
    return when {
        uiState.monocularPresentationActive && uiState.monocularDisplayMode == MonocularDisplayMode.Mirror -> {
            "MONOCULAR MIRROR"
        }
        uiState.monocularPresentationActive -> {
            when (uiState.monocularDisplayMode) {
                MonocularDisplayMode.SyntheticStereoLow -> "SYNTH LOW"
                MonocularDisplayMode.SyntheticStereoMedium -> "SYNTH MED"
                MonocularDisplayMode.SyntheticStereoHigh -> "SYNTH HIGH"
                MonocularDisplayMode.Mirror -> "MONOCULAR MIRROR"
            }
        }
        hideVisibleFeed && thermalMode != ThermalOverlayMode.Off -> {
            "THERMAL ONLY ${thermalPreviewVisiblePercent}%"
        }
        thermalMode != ThermalOverlayMode.Off -> {
            "THERMAL ${thermalPreviewVisiblePercent}%"
        }
        else -> "VISIBLE"
    }
}

private fun NevexMenuUiState.liveValidationIndicatorText(): String {
    val profileLabel = missionProfile.validationIndicatorLabel()
    val thermalLabel = displaySettings.thermalVisualMode.label.uppercase(Locale.US)
    return "$profileLabel • $thermalLabel"
}

private fun MissionProfile.validationIndicatorLabel(): String {
    return when (this) {
        MissionProfile.Inspection -> "INSPECTION"
        MissionProfile.Rescue -> "RESCUE"
        MissionProfile.Tactical -> "TACTICAL / POLICE"
        MissionProfile.Marine -> "MARINE"
    }
}

@Composable
private fun StatusPill(
    title: String,
    subtitle: String?,
    accentColor: Color,
    modifier: Modifier = Modifier,
) {
    Surface(
        modifier = modifier,
        color = NevexPanelStrong.copy(alpha = 0.72f),
        border = BorderStroke(1.dp, NevexBorder),
        shape = CircleShape,
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(10.dp)
                    .clip(CircleShape)
                    .background(accentColor),
            )
            Column {
                Text(
                    text = title,
                    style = MaterialTheme.typography.labelLarge,
                    color = NevexTextPrimary,
                )
                if (!subtitle.isNullOrBlank()) {
                    Text(
                        text = subtitle,
                        style = MaterialTheme.typography.bodySmall,
                        color = NevexTextSecondary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
    }
}

private fun liveViewStatusAccentColor(uiState: NevexXrUiState): Color {
    return when {
        uiState.errorMessage != null -> NevexDanger
        uiState.isHealthy -> NevexSuccess
        uiState.hasLiveFrame -> NevexAccent
        else -> NevexAccent
    }
}

@Composable
private fun premiumBackdropBrush(): Brush {
    return Brush.linearGradient(
        colors = listOf(
            NevexBackground,
            NevexBackgroundDeep,
            Color(0xFF041B2A),
        ),
    )
}

private fun StereoPresentationTarget.toDiagnosticsLabel(): String {
    return when (this) {
        StereoPresentationTarget.Fallback2DPreview -> "2D fallback preview"
        StereoPresentationTarget.SpatialPanels -> "XR spatial panels"
        StereoPresentationTarget.FutureSceneCoreSurface -> "Future SceneCore surface"
    }
}

private fun StereoFrameLayoutHint.toDiagnosticsLabel(): String {
    return when (this) {
        StereoFrameLayoutHint.DualEyeBitmaps -> "Dual-eye bitmaps"
        StereoFrameLayoutHint.FutureSceneCoreSurface -> "Future SceneCore surface"
    }
}

private fun StereoPresentationTarget.toPanelLogLabel(): String {
    return when (this) {
        StereoPresentationTarget.Fallback2DPreview -> "fallback"
        StereoPresentationTarget.SpatialPanels -> "spatial"
        StereoPresentationTarget.FutureSceneCoreSurface -> "future-surface"
    }
}

private fun shouldSuppressThermalHud(
    menuScreen: NevexMenuScreen,
): Boolean {
    return menuScreen == NevexMenuScreen.ThermalAlignment ||
        menuScreen == NevexMenuScreen.ThermalAutoCalibration
}

private data class PendingEyeSurfaceFrame(
    val bitmap: android.graphics.Bitmap?,
    val syntheticProfile: MonocularSyntheticRenderProfile?,
    val experimentMode: PresenterExperimentMode,
    val frameId: Long?,
    val receivedAtElapsedNanos: Long?,
    val decodedAtElapsedNanos: Long?,
    val frameStatePublishedAtElapsedNanos: Long?,
    val presenterReceivedAtElapsedNanos: Long?,
    val preDecodeQueueWaitNanos: Long?,
    val decodeIdleGapNanos: Long?,
    val generation: Long,
)

private data class HeadsetStereoSurfaceFrame(
    val frameId: Long?,
    val leftBitmap: Bitmap?,
    val rightBitmap: Bitmap?,
    val leftSyntheticProfile: MonocularSyntheticRenderProfile?,
    val rightSyntheticProfile: MonocularSyntheticRenderProfile?,
    val sourceEye: String,
    val edgeMode: Boolean,
    val hideVisibleFeed: Boolean,
    val generation: Long,
)

private data class HeadsetStereoRenderConfig(
    val sourceEye: String,
    val monocularPresentationActive: Boolean,
    val monocularDisplayMode: MonocularDisplayMode,
    val edgeMode: Boolean,
    val hideVisibleFeed: Boolean,
)

private class HeadsetStereoSurfaceRenderer {
    private val latestFrame = AtomicReference<HeadsetStereoSurfaceFrame?>(null)
    private val renderLoopRunning = AtomicBoolean(false)
    private val lastRenderedGeneration = AtomicLong(0L)
    private val nextFrameGeneration = AtomicLong(0L)
    private val surfaceRef = AtomicReference<android.view.Surface?>(null)
    private val released = AtomicBoolean(false)
    private val attachCount = AtomicLong(0L)
    private val detachCount = AtomicLong(0L)
    private val presentedCount = AtomicLong(0L)
    private val renderExecutor = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "NevexHeadsetStereoSurfaceRender").apply {
            isDaemon = true
        }
    }
    private val bitmapPaint = Paint(Paint.FILTER_BITMAP_FLAG).apply {
        isFilterBitmap = true
        isDither = true
    }
    private val sourceRect = Rect()
    private val drawBounds = RectF()
    private val lastLoggedFrameId = AtomicLong(-1L)

    fun nextGeneration(): Long = nextFrameGeneration.incrementAndGet()

    fun attachSurface(surface: android.view.Surface) {
        if (released.get()) {
            Log.w(UI_LOG_TAG, "XR STEREO SURFACE attach_ignored rendererReleased=true")
            return
        }
        val attachIndex = attachCount.incrementAndGet()
        surfaceRef.set(surface)
        Log.i(
            UI_LOG_TAG,
            "XR STEREO SURFACE attached attachCount=$attachIndex " +
                "surfaceId=${System.identityHashCode(surface)} " +
                "layoutSeparatedEyes=false paneClipping=false",
        )
        requestRender()
    }

    fun detachSurface(surface: android.view.Surface) {
        val detachIndex = detachCount.incrementAndGet()
        surfaceRef.compareAndSet(surface, null)
        Log.i(
            UI_LOG_TAG,
            "XR STEREO SURFACE detached detachCount=$detachIndex " +
                "surfaceId=${System.identityHashCode(surface)}",
        )
    }

    fun submitFrame(frame: HeadsetStereoSurfaceFrame) {
        if (released.get()) {
            return
        }
        latestFrame.set(frame)
        requestRender()
    }

    fun release() {
        if (!released.compareAndSet(false, true)) {
            return
        }
        surfaceRef.set(null)
        latestFrame.set(null)
        renderExecutor.shutdownNow()
        Log.i(
            UI_LOG_TAG,
            "XR STEREO SURFACE renderer_released " +
                "attachCount=${attachCount.get()} detachCount=${detachCount.get()} " +
                "presentedCount=${presentedCount.get()}",
        )
    }

    private fun requestRender() {
        if (released.get()) {
            return
        }
        val surface = surfaceRef.get() ?: return
        if (!surface.isValid) {
            return
        }
        val generation = latestFrame.get()?.generation ?: return
        if (generation <= lastRenderedGeneration.get()) {
            return
        }
        if (!renderLoopRunning.compareAndSet(false, true)) {
            return
        }
        try {
            renderExecutor.execute {
                try {
                    while (true) {
                        val currentSurface = surfaceRef.get() ?: break
                        if (released.get() || !currentSurface.isValid) {
                            break
                        }
                        val frame = latestFrame.get() ?: break
                        if (frame.generation <= lastRenderedGeneration.get()) {
                            break
                        }
                        drawLatestFrame(currentSurface, frame)
                    }
                } finally {
                    renderLoopRunning.set(false)
                    val currentSurface = surfaceRef.get()
                    val currentGeneration = latestFrame.get()?.generation ?: 0L
                    if (
                        !released.get() &&
                        currentSurface != null &&
                        currentSurface.isValid &&
                        currentGeneration > lastRenderedGeneration.get()
                    ) {
                        requestRender()
                    }
                }
            }
        } catch (_: RejectedExecutionException) {
            renderLoopRunning.set(false)
        }
    }

    private fun drawLatestFrame(
        surface: android.view.Surface,
        frame: HeadsetStereoSurfaceFrame,
    ) {
        if (released.get()) {
            return
        }
        val canvas = try {
            surface.lockCanvas(null)
        } catch (_: IllegalArgumentException) {
            null
        } catch (_: IllegalStateException) {
            null
        } ?: return
        try {
            drawStereoFrame(canvas, frame)
        } finally {
            try {
                surface.unlockCanvasAndPost(canvas)
            } catch (_: IllegalArgumentException) {
                return
            }
        }
        lastRenderedGeneration.set(frame.generation)
        val nextPresentedCount = presentedCount.incrementAndGet()
        if (
            nextPresentedCount == 1L ||
            nextPresentedCount % EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES == 0L
        ) {
            Log.i(
                UI_LOG_TAG,
                "XR FRAME PRESENTED stereo_surface frameId=${frame.frameId ?: -1L} " +
                    "generation=${frame.generation} presentedCount=$nextPresentedCount " +
                    "surfaceId=${System.identityHashCode(surface)}",
            )
        }
    }

    private fun drawStereoFrame(
        canvas: Canvas,
        frame: HeadsetStereoSurfaceFrame,
    ) {
        canvas.drawColor(AndroidColor.BLACK)
        if (frame.hideVisibleFeed) {
            return
        }

        val fullWidth = canvas.width
        val fullHeight = canvas.height
        val eyeWidth = (fullWidth / 2f).roundToInt()
        val leftViewport = Rect(0, 0, eyeWidth, fullHeight)
        val rightViewport = Rect(eyeWidth, 0, fullWidth, fullHeight)

        drawEyeIntoStereoViewport(
            canvas = canvas,
            viewport = leftViewport,
            bitmap = frame.leftBitmap,
            syntheticProfile = frame.leftSyntheticProfile,
            frameId = frame.frameId,
            eye = StereoEyePanel.Left,
            sourceEye = frame.sourceEye,
            edgeMode = frame.edgeMode,
        )
        drawEyeIntoStereoViewport(
            canvas = canvas,
            viewport = rightViewport,
            bitmap = frame.rightBitmap,
            syntheticProfile = frame.rightSyntheticProfile,
            frameId = frame.frameId,
            eye = StereoEyePanel.Right,
            sourceEye = frame.sourceEye,
            edgeMode = frame.edgeMode,
        )
    }

    private fun drawEyeIntoStereoViewport(
        canvas: Canvas,
        viewport: Rect,
        bitmap: Bitmap?,
        syntheticProfile: MonocularSyntheticRenderProfile?,
        frameId: Long?,
        eye: StereoEyePanel,
        sourceEye: String,
        edgeMode: Boolean,
    ) {
        if (bitmap == null) {
            return
        }
        val drawGeometry = resolveQuarterTurnDrawGeometry(
            bitmapWidth = bitmap.width,
            bitmapHeight = bitmap.height,
            canvasWidth = viewport.width(),
            canvasHeight = viewport.height(),
            rotationDegrees = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
        )
        maybeLogStereoSurfaceDraw(
            eye = eye,
            frameId = frameId,
            sourceEye = sourceEye,
            bitmap = bitmap,
            viewport = viewport,
            drawGeometry = drawGeometry,
            synthetic = syntheticProfile != null,
            edgeMode = edgeMode,
            lastLoggedFrameId = lastLoggedFrameId,
        )

        canvas.save()
        canvas.clipRect(viewport)
        canvas.translate(
            viewport.exactCenterX(),
            viewport.exactCenterY(),
        )
        canvas.rotate(FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES)
        if (syntheticProfile == null) {
            drawBounds.set(
                drawGeometry.left,
                drawGeometry.top,
                drawGeometry.right,
                drawGeometry.bottom,
            )
            canvas.drawBitmap(bitmap, null, drawBounds, bitmapPaint)
        } else {
            drawMonocularSyntheticBitmap(
                canvas = canvas,
                bitmap = bitmap,
                drawWidth = drawGeometry.drawWidth,
                drawHeight = drawGeometry.drawHeight,
                profile = syntheticProfile,
                sourceRect = sourceRect,
                drawBounds = drawBounds,
                paint = bitmapPaint,
            )
        }
        canvas.restore()
    }
}

private class StereoEyeSurfaceView(
    context: Context,
) : SurfaceView(context), SurfaceHolder.Callback {
    private val sourceRect = Rect()
    private val drawBounds = RectF()
    private val bitmapPaint = Paint(Paint.FILTER_BITMAP_FLAG)
    private val testPatternBackgroundPaint = Paint().apply {
        color = AndroidColor.rgb(8, 16, 26)
    }
    private val testPatternAccentPaint = Paint().apply {
        color = AndroidColor.rgb(0, 198, 255)
    }
    private val testPatternSecondaryPaint = Paint().apply {
        color = AndroidColor.rgb(60, 255, 180)
    }
    private val testPatternOutlinePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = AndroidColor.WHITE
        style = Paint.Style.STROKE
        strokeWidth = 4f
    }
    private val renderExecutor = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "NevexEyeSurfaceRender").apply {
            isDaemon = true
        }
    }
    private val latestFrame = AtomicReference<PendingEyeSurfaceFrame?>(null)
    private val renderLoopRunning = AtomicBoolean(false)
    private val surfaceReady = AtomicBoolean(false)
    private val released = AtomicBoolean(false)
    private val lastRenderedGeneration = AtomicLong(0L)
    private val nextFrameGeneration = AtomicLong(0L)
    private var collectorJob: Job? = null
    private var boundEye: StereoEyePanel? = null
    private var boundMonocularPresentationActive: Boolean = false
    private var boundMonocularDisplayMode: MonocularDisplayMode = MonocularDisplayMode.Mirror
    private var boundEyeUiState: StateFlow<NevexEyeBitmapUiState>? = null
    private var boundLeftEyeUiState: StateFlow<NevexEyeBitmapUiState>? = null
    private var boundRightEyeUiState: StateFlow<NevexEyeBitmapUiState>? = null
    private var boundMonocularSourceEye: String? = null
    private var boundLifecycleOwner: LifecycleOwner? = null
    private var drawExperimentMode = PresenterExperimentMode.NormalBitmap
    private var presentationReportingEnabled = false
    private var presenterReceiveCallback: ((StereoEyePresenterReceiveEvent) -> Unit)? = null
    private var presentationCallback: ((StereoEyeFramePresentedEvent) -> Unit)? = null
    private var lastLoggedFrameId: Long = -1L
    private var lastLoggedSubmittedFrameId: Long = -1L
    private var lastLoggedDrawnFrameTraceId: Long = -1L
    private var lastReportedDrawnFrameId: Long = -1L

    init {
        setBackgroundColor(AndroidColor.BLACK)
        holder.addCallback(this)
        setZOrderOnTop(false)
    }

    fun bind(
        eye: StereoEyePanel,
        uiState: NevexXrUiState,
        eyeUiState: StateFlow<NevexEyeBitmapUiState>,
        leftEyeUiState: StateFlow<NevexEyeBitmapUiState>,
        rightEyeUiState: StateFlow<NevexEyeBitmapUiState>,
        experimentMode: PresenterExperimentMode,
        lifecycleOwner: LifecycleOwner,
        instrumentationEnabled: Boolean,
        onEyePresenterFrameReceived: (StereoEyePresenterReceiveEvent) -> Unit,
        onFramePresented: (StereoEyeFramePresentedEvent) -> Unit,
    ) {
        presentationReportingEnabled = instrumentationEnabled
        presenterReceiveCallback = onEyePresenterFrameReceived
        presentationCallback = onFramePresented
        val modeChanged = drawExperimentMode != experimentMode
        drawExperimentMode = experimentMode
        if (modeChanged) {
            latestFrame.get()?.let { currentFrame ->
                latestFrame.set(
                    currentFrame.copy(
                        experimentMode = experimentMode,
                        generation = nextFrameGeneration.incrementAndGet(),
                    ),
                )
            }
        }
        if (
            boundEye == eye &&
            boundMonocularPresentationActive == uiState.monocularPresentationActive &&
            boundMonocularDisplayMode == uiState.monocularDisplayMode &&
            boundMonocularSourceEye == uiState.monocularSourceEye &&
            boundEyeUiState === eyeUiState &&
            boundLeftEyeUiState === leftEyeUiState &&
            boundRightEyeUiState === rightEyeUiState &&
            boundLifecycleOwner === lifecycleOwner &&
            collectorJob != null
        ) {
            if (modeChanged) {
                requestRender()
            }
            return
        }

        collectorJob?.cancel()
        boundEye = eye
        boundMonocularPresentationActive = uiState.monocularPresentationActive
        boundMonocularDisplayMode = uiState.monocularDisplayMode
        boundMonocularSourceEye = uiState.monocularSourceEye
        boundEyeUiState = eyeUiState
        boundLeftEyeUiState = leftEyeUiState
        boundRightEyeUiState = rightEyeUiState
        boundLifecycleOwner = lifecycleOwner
        lastLoggedFrameId = -1L
        lastLoggedSubmittedFrameId = -1L
        lastLoggedDrawnFrameTraceId = -1L
        lastReportedDrawnFrameId = -1L
        latestFrame.set(null)
        lastRenderedGeneration.set(0L)
        nextFrameGeneration.set(0L)

        collectorJob = lifecycleOwner.lifecycleScope.launch {
            kotlinx.coroutines.flow.combine(
                eyeUiState,
                leftEyeUiState,
                rightEyeUiState,
            ) { currentEyeState, currentLeftEyeState, currentRightEyeState ->
                Triple(currentEyeState, currentLeftEyeState, currentRightEyeState)
            }.collectLatest { (eyeState, leftEyeState, rightEyeState) ->
                val presenterReceivedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
                if ((eyeState.frameId ?: -1L) < lastReportedDrawnFrameId) {
                    lastReportedDrawnFrameId = -1L
                }
                val effectiveBitmap = effectiveEyeBitmap(
                    eye = eye,
                    uiState = uiState,
                    eyeState = eyeState,
                    leftEyeState = leftEyeState,
                    rightEyeState = rightEyeState,
                )
                val nextFrame = PendingEyeSurfaceFrame(
                    bitmap = effectiveBitmap,
                    syntheticProfile = resolveMonocularSyntheticRenderProfile(
                        uiState = uiState,
                        eye = eye,
                    ),
                    experimentMode = drawExperimentMode,
                    frameId = eyeState.frameId,
                    receivedAtElapsedNanos = eyeState.receivedAtElapsedNanos,
                    decodedAtElapsedNanos = eyeState.decodedAtElapsedNanos,
                    frameStatePublishedAtElapsedNanos = eyeState.frameStatePublishedAtElapsedNanos,
                    presenterReceivedAtElapsedNanos = presenterReceivedAtElapsedNanos,
                    preDecodeQueueWaitNanos = eyeState.preDecodeQueueWaitNanos,
                    decodeIdleGapNanos = eyeState.decodeIdleGapNanos,
                    generation = nextFrameGeneration.incrementAndGet(),
                )
                val previousPendingFrame = latestFrame.getAndSet(nextFrame)
                val supersededPendingFrame = previousPendingFrame != null &&
                    previousPendingFrame.generation > lastRenderedGeneration.get() &&
                    previousPendingFrame.frameId != null &&
                    previousPendingFrame.frameId != eyeState.frameId
                maybeReportEyePresenterReceived(
                    eye = eye,
                    eyeState = eyeState,
                    presenterReceivedAtElapsedNanos = presenterReceivedAtElapsedNanos,
                    supersededPendingFrame = supersededPendingFrame,
                )
                maybeLogEyeUpdate(eye, eyeState)
                maybeLogRenderSubmission(eye, nextFrame)
                requestRender()
            }
        }
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        surfaceReady.set(true)
        lastRenderedGeneration.set(0L)
        logSurfaceState("surface created")
        clearSurface()
        requestRender()
    }

    override fun surfaceChanged(
        holder: SurfaceHolder,
        format: Int,
        width: Int,
        height: Int,
    ) {
        surfaceReady.set(true)
        lastRenderedGeneration.set(0L)
        logSurfaceState("surface changed format=$format size=${width}x${height}")
        requestRender()
    }

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        surfaceReady.set(false)
        logSurfaceState("surface destroyed")
    }

    override fun onDetachedFromWindow() {
        collectorJob?.cancel()
        collectorJob = null
        boundEye = null
        boundMonocularPresentationActive = false
        boundMonocularDisplayMode = MonocularDisplayMode.Mirror
        boundMonocularSourceEye = null
        boundEyeUiState = null
        boundLeftEyeUiState = null
        boundRightEyeUiState = null
        boundLifecycleOwner = null
        presentationReportingEnabled = false
        presenterReceiveCallback = null
        presentationCallback = null
        lastReportedDrawnFrameId = -1L
        latestFrame.set(null)
        released.set(true)
        surfaceReady.set(false)
        renderExecutor.shutdownNow()
        super.onDetachedFromWindow()
    }

    private fun maybeLogEyeUpdate(
        eye: StereoEyePanel,
        eyeState: NevexEyeBitmapUiState,
    ) {
        val frameId = eyeState.frameId ?: return
        val bitmapIdentityHash = eyeState.bitmapIdentityHash ?: return
        if (lastLoggedFrameId >= 0L && frameId - lastLoggedFrameId < EYE_UPDATE_LOG_INTERVAL_FRAMES) {
            return
        }
        lastLoggedFrameId = frameId
        Log.i(
            UI_LOG_TAG,
            "${eye.title} panel active: frameId=$frameId bitmapId=$bitmapIdentityHash " +
                "peerBitmapId=${eyeState.peerBitmapIdentityHash ?: -1} " +
                "independentFrameData=${eyeState.independentFrameData}",
        )
    }

    private fun maybeLogRenderSubmission(
        eye: StereoEyePanel,
        frame: PendingEyeSurfaceFrame,
    ) {
        val frameId = frame.frameId ?: return
        if (
            lastLoggedSubmittedFrameId >= 0L &&
            frameId - lastLoggedSubmittedFrameId < EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES
        ) {
            return
        }
        lastLoggedSubmittedFrameId = frameId
        val bitmap = frame.bitmap
        Log.i(
            UI_LOG_TAG,
            "${eye.title} render submit: frameId=$frameId generation=${frame.generation} " +
                "bitmapId=${bitmap?.let(System::identityHashCode) ?: -1} " +
                "bitmapSize=${bitmap?.width ?: -1}x${bitmap?.height ?: -1} " +
                "surfaceReady=${surfaceReady.get()} shown=$isShown attached=$isAttachedToWindow " +
                "windowVisibility=$windowVisibility alpha=$alpha view=${width}x${height} " +
                "surfaceFrame=${holder.surfaceFrame.width()}x${holder.surfaceFrame.height()}",
        )
    }

    private fun maybeReportEyePresenterReceived(
        eye: StereoEyePanel,
        eyeState: NevexEyeBitmapUiState,
        presenterReceivedAtElapsedNanos: Long,
        supersededPendingFrame: Boolean,
    ) {
        if (!presentationReportingEnabled) {
            return
        }
        val frameId = eyeState.frameId ?: return
        val receivedAtElapsedNanos = eyeState.receivedAtElapsedNanos ?: return
        val decodedAtElapsedNanos = eyeState.decodedAtElapsedNanos ?: return
        val frameStatePublishedAtElapsedNanos = eyeState.frameStatePublishedAtElapsedNanos ?: return
        presenterReceiveCallback?.invoke(
            StereoEyePresenterReceiveEvent(
                eye = eye.eyeId,
                experimentMode = drawExperimentMode,
                frameId = frameId,
                receivedAtElapsedNanos = receivedAtElapsedNanos,
                decodedAtElapsedNanos = decodedAtElapsedNanos,
                frameStatePublishedAtElapsedNanos = frameStatePublishedAtElapsedNanos,
                presenterReceivedAtElapsedNanos = presenterReceivedAtElapsedNanos,
                preDecodeQueueWaitNanos = eyeState.preDecodeQueueWaitNanos,
                decodeIdleGapNanos = eyeState.decodeIdleGapNanos,
                supersededPendingFrame = supersededPendingFrame,
            ),
        )
    }

    private fun maybeReportFramePresented(
        frame: PendingEyeSurfaceFrame,
        lockStartedAtElapsedNanos: Long,
        lockCompletedAtElapsedNanos: Long,
        unlockStartedAtElapsedNanos: Long,
        unlockCompletedAtElapsedNanos: Long,
        presentedAtElapsedNanos: Long,
    ) {
        if (!presentationReportingEnabled) {
            return
        }
        val eye = boundEye?.eyeId ?: return
        val frameId = frame.frameId ?: return
        val receivedAtElapsedNanos = frame.receivedAtElapsedNanos ?: return
        val decodedAtElapsedNanos = frame.decodedAtElapsedNanos ?: return
        val frameStatePublishedAtElapsedNanos = frame.frameStatePublishedAtElapsedNanos ?: return
        val presenterReceivedAtElapsedNanos = frame.presenterReceivedAtElapsedNanos ?: return
        if (frameId == lastReportedDrawnFrameId) {
            return
        }
        lastReportedDrawnFrameId = frameId
        presentationCallback?.invoke(
            StereoEyeFramePresentedEvent(
                eye = eye,
                experimentMode = frame.experimentMode,
                frameId = frameId,
                receivedAtElapsedNanos = receivedAtElapsedNanos,
                decodedAtElapsedNanos = decodedAtElapsedNanos,
                frameStatePublishedAtElapsedNanos = frameStatePublishedAtElapsedNanos,
                presenterReceivedAtElapsedNanos = presenterReceivedAtElapsedNanos,
                preDecodeQueueWaitNanos = frame.preDecodeQueueWaitNanos,
                decodeIdleGapNanos = frame.decodeIdleGapNanos,
                lockStartedAtElapsedNanos = lockStartedAtElapsedNanos,
                lockCompletedAtElapsedNanos = lockCompletedAtElapsedNanos,
                unlockStartedAtElapsedNanos = unlockStartedAtElapsedNanos,
                unlockCompletedAtElapsedNanos = unlockCompletedAtElapsedNanos,
                presentedAtElapsedNanos = presentedAtElapsedNanos,
            ),
        )
    }

    private fun requestRender() {
        if (!surfaceReady.get() || released.get() || !hasUndrawnFrame()) {
            return
        }
        if (!renderLoopRunning.compareAndSet(false, true)) {
            return
        }
        try {
            renderExecutor.execute {
                try {
                    while (surfaceReady.get() && !released.get() && hasUndrawnFrame()) {
                        if (!drawLatestFrame()) {
                            break
                        }
                    }
                } finally {
                    renderLoopRunning.set(false)
                    if (surfaceReady.get() && !released.get() && hasUndrawnFrame()) {
                        requestRender()
                    }
                }
            }
        } catch (_: RejectedExecutionException) {
            renderLoopRunning.set(false)
        }
    }

    private fun hasUndrawnFrame(): Boolean {
        val generation = latestFrame.get()?.generation ?: 0L
        return generation > lastRenderedGeneration.get()
    }

    private fun drawLatestFrame(): Boolean {
        val lockStartedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
        val canvas = lockSurfaceCanvas() ?: return false
        val lockCompletedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
        val frame = latestFrame.get()
        val frameId = frame?.frameId
        val canvasWidth = canvas.width
        val canvasHeight = canvas.height
        var unlockStartedAtElapsedNanos = 0L
        var unlockCompletedAtElapsedNanos = 0L
        try {
            drawFrameForExperiment(canvas = canvas, frame = frame)
        } finally {
            unlockStartedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
            try {
                holder.unlockCanvasAndPost(canvas)
            } catch (_: IllegalArgumentException) {
                return false
            }
            unlockCompletedAtElapsedNanos = SystemClock.elapsedRealtimeNanos()
        }
        if (frame != null) {
            lastRenderedGeneration.set(frame.generation)
            maybeLogDrawPost(
                frame = frame,
                canvasWidth = canvasWidth,
                canvasHeight = canvasHeight,
                frameId = frameId,
            )
            maybeReportFramePresented(
                frame = frame,
                lockStartedAtElapsedNanos = lockStartedAtElapsedNanos,
                lockCompletedAtElapsedNanos = lockCompletedAtElapsedNanos,
                unlockStartedAtElapsedNanos = unlockStartedAtElapsedNanos,
                unlockCompletedAtElapsedNanos = unlockCompletedAtElapsedNanos,
                presentedAtElapsedNanos = SystemClock.elapsedRealtimeNanos(),
            )
        }
        return true
    }

    private fun maybeLogDrawPost(
        frame: PendingEyeSurfaceFrame,
        canvasWidth: Int,
        canvasHeight: Int,
        frameId: Long?,
    ) {
        val resolvedFrameId = frameId ?: return
        if (
            lastLoggedDrawnFrameTraceId >= 0L &&
            resolvedFrameId - lastLoggedDrawnFrameTraceId < EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES
        ) {
            return
        }
        lastLoggedDrawnFrameTraceId = resolvedFrameId
        val bitmap = frame.bitmap
        Log.i(
            UI_LOG_TAG,
            "${boundEye?.title ?: "Eye"} draw posted: frameId=$resolvedFrameId generation=${frame.generation} " +
                "mode=${frame.experimentMode.wireValue} bitmapId=${bitmap?.let(System::identityHashCode) ?: -1} " +
                "bitmapSize=${bitmap?.width ?: -1}x${bitmap?.height ?: -1} canvas=${canvasWidth}x${canvasHeight} " +
                "shown=$isShown attached=$isAttachedToWindow windowVisibility=$windowVisibility " +
                "alpha=$alpha surfaceFrame=${holder.surfaceFrame.width()}x${holder.surfaceFrame.height()}",
        )
    }

    private fun drawFrameForExperiment(
        canvas: Canvas,
        frame: PendingEyeSurfaceFrame?,
    ) {
        when (frame?.experimentMode ?: drawExperimentMode) {
            PresenterExperimentMode.NormalBitmap -> {
                val bitmap = frame?.bitmap
                if (bitmap == null) {
                    canvas.drawColor(AndroidColor.BLACK)
                } else {
                    drawRotatedBitmap(
                        canvas = canvas,
                        bitmap = bitmap,
                        syntheticProfile = frame.syntheticProfile,
                    )
                }
            }

            PresenterExperimentMode.ClearOnly -> {
                canvas.drawColor(AndroidColor.BLACK)
            }

            PresenterExperimentMode.TestPattern -> {
                canvas.drawRect(
                    0f,
                    0f,
                    canvas.width.toFloat(),
                    canvas.height.toFloat(),
                    testPatternBackgroundPaint,
                )
                val width = canvas.width.toFloat()
                val height = canvas.height.toFloat()
                canvas.drawRect(0f, 0f, width * 0.36f, height, testPatternAccentPaint)
                canvas.drawRect(width * 0.64f, 0f, width, height, testPatternSecondaryPaint)
                canvas.drawRect(width * 0.20f, height * 0.18f, width * 0.80f, height * 0.82f, testPatternOutlinePaint)
                canvas.drawLine(0f, 0f, width, height, testPatternOutlinePaint)
                canvas.drawLine(0f, height, width, 0f, testPatternOutlinePaint)
            }

            PresenterExperimentMode.PostOnly -> {
                // Intentionally skip canvas work to isolate lock/post/compositor behavior.
            }
        }
    }

    private fun drawRotatedBitmap(
        canvas: Canvas,
        bitmap: android.graphics.Bitmap,
        syntheticProfile: MonocularSyntheticRenderProfile? = null,
    ) {
        val fitScale = computeQuarterTurnBitmapFitScale(
            bitmapWidth = bitmap.width,
            bitmapHeight = bitmap.height,
            canvasWidth = canvas.width,
            canvasHeight = canvas.height,
        ) * (syntheticProfile?.overscanScale ?: 1f)
        val drawWidth = bitmap.width * fitScale
        val drawHeight = bitmap.height * fitScale
        val halfDrawWidth = drawWidth * 0.5f
        val halfDrawHeight = drawHeight * 0.5f

        canvas.drawColor(AndroidColor.BLACK)
        canvas.save()
        canvas.translate(canvas.width * 0.5f, canvas.height * 0.5f)
        canvas.rotate(EYE_DISPLAY_ROTATION_DEGREES)
        drawBounds.set(
            -halfDrawWidth,
            -halfDrawHeight,
            halfDrawWidth,
            halfDrawHeight,
        )
        if (syntheticProfile == null) {
            canvas.drawBitmap(bitmap, null, drawBounds, bitmapPaint)
        } else {
            drawMonocularSyntheticBitmap(
                canvas = canvas,
                bitmap = bitmap,
                drawWidth = drawWidth,
                drawHeight = drawHeight,
                profile = syntheticProfile,
                sourceRect = sourceRect,
                drawBounds = drawBounds,
                paint = bitmapPaint,
            )
        }
        canvas.restore()
    }

    private fun clearSurface() {
        val canvas = lockSurfaceCanvas() ?: return
        try {
            canvas.drawColor(AndroidColor.BLACK)
        } finally {
            try {
                holder.unlockCanvasAndPost(canvas)
            } catch (_: IllegalArgumentException) {
                return
            }
        }
    }

    private fun lockSurfaceCanvas(): Canvas? {
        if (!surfaceReady.get()) {
            return null
        }
        return try {
            holder.lockCanvas()
        } catch (_: IllegalArgumentException) {
            null
        } catch (_: IllegalStateException) {
            null
        }
    }

    private fun logSurfaceState(event: String) {
        Log.i(
            UI_LOG_TAG,
            "${boundEye?.title ?: "Eye"} $event: shown=$isShown attached=$isAttachedToWindow " +
                "windowVisibility=$windowVisibility alpha=$alpha view=${width}x${height} " +
                "surfaceFrame=${holder.surfaceFrame.width()}x${holder.surfaceFrame.height()}",
        )
    }
}

private fun computeQuarterTurnBitmapFitScale(
    bitmapWidth: Int,
    bitmapHeight: Int,
    canvasWidth: Int,
    canvasHeight: Int,
): Float {
    if (bitmapWidth <= 0 || bitmapHeight <= 0 || canvasWidth <= 0 || canvasHeight <= 0) {
        return 1f
    }
    val rotatedWidth = bitmapHeight.toFloat()
    val rotatedHeight = bitmapWidth.toFloat()
    return min(
        canvasWidth / rotatedWidth,
        canvasHeight / rotatedHeight,
    )
}

private fun computeBitmapFitScale(
    bitmapWidth: Int,
    bitmapHeight: Int,
    canvasWidth: Int,
    canvasHeight: Int,
): Float {
    if (bitmapWidth <= 0 || bitmapHeight <= 0 || canvasWidth <= 0 || canvasHeight <= 0) {
        return 1f
    }
    return min(
        canvasWidth / bitmapWidth.toFloat(),
        canvasHeight / bitmapHeight.toFloat(),
    )
}

private fun normalizeRotationDegrees(
    rotationDegrees: Float,
): Float {
    val normalized = rotationDegrees % 360f
    return if (normalized < 0f) {
        normalized + 360f
    } else {
        normalized
    }
}

private fun usesQuarterTurnGeometry(
    rotationDegrees: Float,
): Boolean {
    val normalizedRotationDegrees = normalizeRotationDegrees(rotationDegrees)
    return (normalizedRotationDegrees - 90f).absoluteValue < 0.5f ||
        (normalizedRotationDegrees - 270f).absoluteValue < 0.5f
}

private fun resolveQuarterTurnDrawGeometry(
    bitmapWidth: Int,
    bitmapHeight: Int,
    canvasWidth: Int,
    canvasHeight: Int,
    rotationDegrees: Float = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
    overscanScale: Float = 1f,
    centerOffsetX: Float = 0f,
    centerOffsetY: Float = 0f,
): QuarterTurnDrawGeometry {
    val fitScale = if (usesQuarterTurnGeometry(rotationDegrees)) {
        computeQuarterTurnBitmapFitScale(
            bitmapWidth = bitmapWidth,
            bitmapHeight = bitmapHeight,
            canvasWidth = canvasWidth,
            canvasHeight = canvasHeight,
        )
    } else {
        computeBitmapFitScale(
            bitmapWidth = bitmapWidth,
            bitmapHeight = bitmapHeight,
            canvasWidth = canvasWidth,
            canvasHeight = canvasHeight,
        )
    } * overscanScale
    val drawWidth = (bitmapWidth * fitScale).coerceAtLeast(1f)
    val drawHeight = (bitmapHeight * fitScale).coerceAtLeast(1f)
    return QuarterTurnDrawGeometry(
        drawWidth = drawWidth,
        drawHeight = drawHeight,
        left = -drawWidth * 0.5f,
        top = -drawHeight * 0.5f,
        right = drawWidth * 0.5f,
        bottom = drawHeight * 0.5f,
        centerOffsetX = centerOffsetX,
        centerOffsetY = centerOffsetY,
    )
}

private fun DrawScope.drawFullscreenHeadsetComposeBitmap(
    bitmap: Bitmap,
    drawGeometry: QuarterTurnDrawGeometry,
    rotationDegrees: Float = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
    drawBounds: RectF,
    paint: Paint,
) {
    drawIntoCanvas { composeCanvas ->
        val nativeCanvas = composeCanvas.nativeCanvas
        nativeCanvas.save()
        nativeCanvas.translate(
            (size.width * 0.5f) + drawGeometry.centerOffsetX,
            (size.height * 0.5f) + drawGeometry.centerOffsetY,
        )
        nativeCanvas.rotate(rotationDegrees)
        drawBounds.set(
            drawGeometry.left,
            drawGeometry.top,
            drawGeometry.right,
            drawGeometry.bottom,
        )
        nativeCanvas.drawBitmap(bitmap, null, drawBounds, paint)
        nativeCanvas.restore()
    }
}

private fun DrawScope.drawMonocularSyntheticHeadsetBitmap(
    bitmap: Bitmap,
    drawGeometry: QuarterTurnDrawGeometry,
    profile: MonocularSyntheticRenderProfile,
    rotationDegrees: Float = FULLSCREEN_HEADSET_FINAL_IMAGE_ROTATION_DEGREES,
    sourceRect: Rect,
    drawBounds: RectF,
    paint: Paint,
) {
    drawIntoCanvas { composeCanvas ->
        val nativeCanvas = composeCanvas.nativeCanvas
        nativeCanvas.save()
        nativeCanvas.translate(
            (size.width * 0.5f) + drawGeometry.centerOffsetX,
            (size.height * 0.5f) + drawGeometry.centerOffsetY,
        )
        nativeCanvas.rotate(rotationDegrees)
        drawMonocularSyntheticBitmap(
            canvas = nativeCanvas,
            bitmap = bitmap,
            drawWidth = drawGeometry.drawWidth,
            drawHeight = drawGeometry.drawHeight,
            profile = profile,
            sourceRect = sourceRect,
            drawBounds = drawBounds,
            paint = paint,
        )
        nativeCanvas.restore()
    }
}

private fun effectiveEyeBitmap(
    eye: StereoEyePanel,
    uiState: NevexXrUiState,
    eyeState: NevexEyeBitmapUiState,
    leftEyeState: NevexEyeBitmapUiState,
    rightEyeState: NevexEyeBitmapUiState,
): Bitmap? {
    val sourceEye = uiState.monocularSourceEye?.lowercase(Locale.US) ?: "right"
    return when {
        !uiState.monocularPresentationActive -> eyeState.bitmap
        eye == StereoEyePanel.Left && sourceEye == "left" -> eyeState.bitmap
        eye == StereoEyePanel.Right && sourceEye == "right" -> eyeState.bitmap
        sourceEye == "left" -> leftEyeState.bitmap ?: eyeState.bitmap
        sourceEye == "right" -> rightEyeState.bitmap ?: eyeState.bitmap
        else -> eyeState.bitmap
    }
}

private fun resolveMonocularSyntheticRenderProfile(
    uiState: NevexXrUiState,
    eye: StereoEyePanel,
): MonocularSyntheticRenderProfile? {
    val sourceEye = uiState.monocularSourceEye?.lowercase(Locale.US) ?: "right"
    val helperEye = when (sourceEye) {
        "left" -> StereoEyePanel.Right
        "right" -> StereoEyePanel.Left
        else -> StereoEyePanel.Left
    }
    if (!uiState.monocularPresentationActive || eye != helperEye) {
        return null
    }
    return when (uiState.monocularDisplayMode) {
        MonocularDisplayMode.Mirror -> null
        MonocularDisplayMode.SyntheticStereoLow -> MonocularSyntheticRenderProfile(
            maxSourceShiftFraction = 0.012f,
            overscanScale = 1.012f,
        )
        MonocularDisplayMode.SyntheticStereoMedium -> MonocularSyntheticRenderProfile(
            maxSourceShiftFraction = 0.020f,
            overscanScale = 1.018f,
        )
        MonocularDisplayMode.SyntheticStereoHigh -> MonocularSyntheticRenderProfile(
            maxSourceShiftFraction = 0.028f,
            overscanScale = 1.024f,
        )
    }
}

private fun buildLiveModeLabel(uiState: NevexXrUiState): String {
    return when {
        uiState.monocularPresentationActive -> {
            if (uiState.monocularDisplayMode == MonocularDisplayMode.Mirror) {
                "Monocular mirror mode"
            } else {
                uiState.monocularDisplayMode.label
            }
        }
        else -> uiState.sourceHealthText
    }
}

private fun buildLiveStatusSubtitle(uiState: NevexXrUiState): String {
    return when {
        uiState.lifecycle == JetsonLifecycle.Connecting && uiState.streamStatusText.contains("reconnecting", ignoreCase = true) -> {
            "Reconnecting..."
        }
        uiState.monocularStatusText != null -> {
            "${buildLiveModeLabel(uiState)} | ${uiState.monocularStatusText}"
        }
        else -> uiState.statusText
    }
}

private fun drawMonocularSyntheticBitmap(
    canvas: Canvas,
    bitmap: Bitmap,
    drawWidth: Float,
    drawHeight: Float,
    profile: MonocularSyntheticRenderProfile,
    sourceRect: Rect,
    drawBounds: RectF,
    paint: Paint,
) {
    for (row in 0 until MONOCULAR_SYNTHETIC_GRID_ROWS) {
        val rowTopFraction = row.toFloat() / MONOCULAR_SYNTHETIC_GRID_ROWS.toFloat()
        val rowBottomFraction = (row + 1).toFloat() / MONOCULAR_SYNTHETIC_GRID_ROWS.toFloat()
        val srcTop = (bitmap.height * rowTopFraction).roundToInt().coerceIn(0, bitmap.height - 1)
        val srcBottom = max(
            srcTop + 1,
            (bitmap.height * rowBottomFraction).roundToInt().coerceIn(1, bitmap.height),
        )
        val dstTop = (-drawHeight * 0.5f) + (drawHeight * rowTopFraction)
        val dstBottom = (-drawHeight * 0.5f) + (drawHeight * rowBottomFraction)
        for (column in 0 until MONOCULAR_SYNTHETIC_GRID_COLUMNS) {
            val leftFraction = column.toFloat() / MONOCULAR_SYNTHETIC_GRID_COLUMNS.toFloat()
            val rightFraction = (column + 1).toFloat() / MONOCULAR_SYNTHETIC_GRID_COLUMNS.toFloat()
            val sourceCenterFraction = (leftFraction + rightFraction) * 0.5f
            val weightedShiftFraction = syntheticHorizontalWarpFraction(
                sourceCenterFraction = sourceCenterFraction,
                rowCenterFraction = (rowTopFraction + rowBottomFraction) * 0.5f,
                profile = profile,
            )
            val srcLeft = ((bitmap.width * leftFraction) + (bitmap.width * weightedShiftFraction))
                .roundToInt()
                .coerceIn(0, bitmap.width - 1)
            val srcRight = max(
                srcLeft + 1,
                ((bitmap.width * rightFraction) + (bitmap.width * weightedShiftFraction))
                    .roundToInt()
                    .coerceIn(1, bitmap.width),
            )
            sourceRect.set(srcLeft, srcTop, srcRight, srcBottom)
            drawBounds.set(
                (-drawWidth * 0.5f) + (drawWidth * leftFraction),
                dstTop,
                (-drawWidth * 0.5f) + (drawWidth * rightFraction),
                dstBottom,
            )
            canvas.drawBitmap(bitmap, sourceRect, drawBounds, paint)
        }
    }
}

private fun DrawScope.drawQuarterTurnComposeBitmap(
    bitmap: androidx.compose.ui.graphics.ImageBitmap,
) {
    val fitScale = computeQuarterTurnBitmapFitScale(
        bitmapWidth = bitmap.width,
        bitmapHeight = bitmap.height,
        canvasWidth = size.width.roundToInt(),
        canvasHeight = size.height.roundToInt(),
    )
    val drawWidth = (bitmap.width * fitScale).roundToInt().coerceAtLeast(1)
    val drawHeight = (bitmap.height * fitScale).roundToInt().coerceAtLeast(1)
    withTransform({
        translate(left = size.width * 0.5f, top = size.height * 0.5f)
        rotate(degrees = EYE_DISPLAY_ROTATION_DEGREES)
    }) {
        drawImage(
            image = bitmap,
            dstOffset = IntOffset(
                x = (-drawWidth * 0.5f).roundToInt(),
                y = (-drawHeight * 0.5f).roundToInt(),
            ),
            dstSize = IntSize(drawWidth, drawHeight),
        )
    }
}

private fun DrawScope.drawMonocularSyntheticComposeBitmap(
    bitmap: androidx.compose.ui.graphics.ImageBitmap,
    profile: MonocularSyntheticRenderProfile,
    rotationDegrees: Float = EYE_DISPLAY_ROTATION_DEGREES,
) {
    val fitScale = computeQuarterTurnBitmapFitScale(
        bitmapWidth = bitmap.width,
        bitmapHeight = bitmap.height,
        canvasWidth = size.width.roundToInt(),
        canvasHeight = size.height.roundToInt(),
    ) * profile.overscanScale
    val drawWidth = bitmap.width * fitScale
    val drawHeight = bitmap.height * fitScale
    val meshColumns = MONOCULAR_SYNTHETIC_GRID_COLUMNS
    val meshRows = MONOCULAR_SYNTHETIC_GRID_ROWS
    withTransform({
        translate(left = size.width * 0.5f, top = size.height * 0.5f)
        rotate(degrees = rotationDegrees)
    }) {
        for (row in 0 until meshRows) {
            val rowTopFraction = row.toFloat() / meshRows.toFloat()
            val rowBottomFraction = (row + 1).toFloat() / meshRows.toFloat()
            val srcTop = (bitmap.height * rowTopFraction).roundToInt().coerceIn(0, bitmap.height - 1)
            val srcBottom = max(
                srcTop + 1,
                (bitmap.height * rowBottomFraction).roundToInt().coerceIn(1, bitmap.height),
            )
            val dstTop = (-drawHeight * 0.5f) + (drawHeight * rowTopFraction)
            val dstBottom = (-drawHeight * 0.5f) + (drawHeight * rowBottomFraction)
            for (column in 0 until meshColumns) {
                val leftFraction = column.toFloat() / meshColumns.toFloat()
                val rightFraction = (column + 1).toFloat() / meshColumns.toFloat()
                val sourceCenterFraction = (leftFraction + rightFraction) * 0.5f
                val weightedShiftFraction = syntheticHorizontalWarpFraction(
                    sourceCenterFraction = sourceCenterFraction,
                    rowCenterFraction = (rowTopFraction + rowBottomFraction) * 0.5f,
                    profile = profile,
                )
                val srcLeft = ((bitmap.width * leftFraction) + (bitmap.width * weightedShiftFraction))
                    .roundToInt()
                    .coerceIn(0, bitmap.width - 1)
                val srcRight = max(
                    srcLeft + 1,
                    ((bitmap.width * rightFraction) + (bitmap.width * weightedShiftFraction))
                        .roundToInt()
                        .coerceIn(1, bitmap.width),
                )
                drawImage(
                    image = bitmap,
                    srcOffset = IntOffset(srcLeft, srcTop),
                    srcSize = IntSize(srcRight - srcLeft, srcBottom - srcTop),
                    dstOffset = IntOffset(
                        x = ((-drawWidth * 0.5f) + (drawWidth * leftFraction)).roundToInt(),
                        y = dstTop.roundToInt(),
                    ),
                    dstSize = IntSize(
                        width = max(1, (drawWidth * (rightFraction - leftFraction)).roundToInt()),
                        height = max(1, (dstBottom - dstTop).roundToInt()),
                    ),
                )
            }
        }
    }
}

private fun maybeLogFinalRotatedHeadsetDraw(
    eye: StereoEyePanel,
    frameId: Long?,
    sourceEye: String?,
    drawVariant: String,
    bitmap: Bitmap,
    canvasSize: androidx.compose.ui.geometry.Size,
    drawGeometry: QuarterTurnDrawGeometry,
    rotationDegrees: Float,
    synthetic: Boolean,
    edgeMode: Boolean,
    lastLoggedFrameId: AtomicLong,
) {
    val resolvedFrameId = frameId ?: return
    val previousLoggedFrameId = lastLoggedFrameId.get()
    if (
        previousLoggedFrameId >= 0L &&
        resolvedFrameId - previousLoggedFrameId < EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES
    ) {
        return
    }
    lastLoggedFrameId.set(resolvedFrameId)
    val normalizedRotationDegrees = normalizeRotationDegrees(rotationDegrees)
    val geometryMode = if (usesQuarterTurnGeometry(rotationDegrees)) "quarter_turn" else "upright"
    Log.i(
        UI_LOG_TAG,
        "XR FINAL ROTATED DRAW eye=${eye.title} frameId=$resolvedFrameId " +
            "sourceEye=${sourceEye ?: "right"} " +
            "variant=$drawVariant bitmap=${bitmap.width}x${bitmap.height} " +
            "canvas=${canvasSize.width.traceFormat()}x${canvasSize.height.traceFormat()} " +
            "draw=${drawGeometry.drawWidth.traceFormat()}x${drawGeometry.drawHeight.traceFormat()} " +
            "centerOffset=${drawGeometry.centerOffsetX.traceFormat()}," +
            "${drawGeometry.centerOffsetY.traceFormat()} " +
            "dst=${drawGeometry.left.traceFormat()},${drawGeometry.top.traceFormat()}," +
            "${drawGeometry.right.traceFormat()},${drawGeometry.bottom.traceFormat()} " +
            "rotationDegrees=$rotationDegrees normalizedRotationDegrees=${normalizedRotationDegrees.traceFormat()} " +
            "geometry=$geometryMode paneClipping=false synthetic=$synthetic edgeMode=$edgeMode",
    )
}

private fun maybeLogStereoSurfaceDraw(
    eye: StereoEyePanel,
    frameId: Long?,
    sourceEye: String,
    bitmap: Bitmap,
    viewport: Rect,
    drawGeometry: QuarterTurnDrawGeometry,
    synthetic: Boolean,
    edgeMode: Boolean,
    lastLoggedFrameId: AtomicLong,
) {
    val resolvedFrameId = frameId ?: return
    val previousLoggedFrameId = lastLoggedFrameId.get()
    if (
        previousLoggedFrameId >= 0L &&
        resolvedFrameId - previousLoggedFrameId < EYE_RENDER_TRACE_LOG_INTERVAL_FRAMES
    ) {
        return
    }
    lastLoggedFrameId.set(resolvedFrameId)
    Log.i(
        UI_LOG_TAG,
        "XR STEREO SURFACE DRAW eye=${eye.title} frameId=$resolvedFrameId " +
            "sourceEye=$sourceEye bitmap=${bitmap.width}x${bitmap.height} " +
            "viewport=${viewport.width()}x${viewport.height()}@${viewport.left},${viewport.top} " +
            "draw=${drawGeometry.drawWidth.traceFormat()}x${drawGeometry.drawHeight.traceFormat()} " +
            "dst=${drawGeometry.left.traceFormat()},${drawGeometry.top.traceFormat()}," +
            "${drawGeometry.right.traceFormat()},${drawGeometry.bottom.traceFormat()} " +
            "projectionOffsetPx=0 paneClipping=false layoutSeparatedEyes=false " +
            "synthetic=$synthetic edgeMode=$edgeMode",
    )
}

private fun resolveHeadsetEyeCenterOffsetX(
    eye: StereoEyePanel,
    canvasWidth: Float,
): Float {
    val baseOffset = canvasWidth * HeadsetImmersiveEyeCenterShiftFraction
    return when (eye) {
        StereoEyePanel.Left -> -baseOffset
        StereoEyePanel.Right -> baseOffset
    }
}

private fun syntheticHorizontalWarpFraction(
    sourceCenterFraction: Float,
    rowCenterFraction: Float,
    profile: MonocularSyntheticRenderProfile,
): Float {
    val horizontalDistanceFromCenter = ((sourceCenterFraction - 0.5f).absoluteValue / 0.5f)
        .coerceIn(0f, 1f)
    val centerWeight = 1f - horizontalDistanceFromCenter
    val verticalBias = 1f - (((rowCenterFraction - 0.52f).absoluteValue / 0.52f).coerceIn(0f, 1f))
    val nearFieldWeight = (centerWeight * centerWeight * 0.78f) + (verticalBias * 0.22f)
    val edgeFalloff = (1f - (horizontalDistanceFromCenter * horizontalDistanceFromCenter))
        .coerceIn(0f, 1f)
    return profile.maxSourceShiftFraction * nearFieldWeight * edgeFalloff
}

private fun DrawScope.drawComposeTestPattern() {
    drawRect(color = Color(0xFF08101A))
    drawRect(
        color = Color(0xFF00C6FF),
        topLeft = androidx.compose.ui.geometry.Offset.Zero,
        size = size.copy(width = size.width * 0.36f),
    )
    drawRect(
        color = Color(0xFF3CFFB4),
        topLeft = androidx.compose.ui.geometry.Offset(x = size.width * 0.64f, y = 0f),
        size = size.copy(width = size.width * 0.36f),
    )
    drawRect(
        color = Color.White,
        topLeft = androidx.compose.ui.geometry.Offset(x = size.width * 0.20f, y = size.height * 0.18f),
        size = androidx.compose.ui.geometry.Size(
            width = size.width * 0.60f,
            height = size.height * 0.64f,
        ),
        style = androidx.compose.ui.graphics.drawscope.Stroke(width = 4f),
    )
    drawLine(
        color = Color.White,
        start = androidx.compose.ui.geometry.Offset.Zero,
        end = androidx.compose.ui.geometry.Offset(x = size.width, y = size.height),
        strokeWidth = 4f,
    )
    drawLine(
        color = Color.White,
        start = androidx.compose.ui.geometry.Offset(x = 0f, y = size.height),
        end = androidx.compose.ui.geometry.Offset(x = size.width, y = 0f),
        strokeWidth = 4f,
    )
}

private fun Modifier.traceLayoutNode(tag: String): Modifier {
    return onGloballyPositioned { coordinates ->
        val size = coordinates.size
        val positionInRoot = coordinates.positionInRoot()
        val positionInWindow = coordinates.positionInWindow()
        Log.i(
            UI_LOG_TAG,
            "XR host layout: $tag attached=${coordinates.isAttached} " +
                "size=${size.width}x${size.height} " +
                "rootPos=${positionInRoot.x.traceFormat()},${positionInRoot.y.traceFormat()} " +
                "windowPos=${positionInWindow.x.traceFormat()},${positionInWindow.y.traceFormat()}",
        )
    }
}

private fun Modifier.traceFirstDraw(tag: String): Modifier = composed {
    val logged = remember { AtomicBoolean(false) }
    drawWithContent {
        if (logged.compareAndSet(false, true)) {
            Log.i(
                UI_LOG_TAG,
                "XR host draw: $tag size=${size.width.traceFormat()}x${size.height.traceFormat()}",
            )
        }
        drawContent()
    }
}

private fun Float.traceFormat(): String {
    return String.format(Locale.US, "%.1f", this)
}

private fun maybeLogComposeCanvasDraw(
    eye: StereoEyePanel,
    mode: PresenterExperimentMode,
    drawSize: androidx.compose.ui.geometry.Size,
    logged: AtomicBoolean,
) {
    if (!logged.compareAndSet(false, true)) {
        return
    }
    Log.i(
        UI_LOG_TAG,
        "${eye.title} compose canvas draw: mode=${mode.wireValue} " +
            "size=${drawSize.width.traceFormat()}x${drawSize.height.traceFormat()}",
    )
}

private data class BitmapContentProbe(
    val nonBlank: Boolean,
    val distinctSamples: Int,
    val maxComponent: Int,
    val samples: String,
) {
    val summary: String
        get() = "nonBlank=$nonBlank distinct=$distinctSamples max=$maxComponent samples=$samples"
}

private fun probeBitmapContent(bitmap: Bitmap): BitmapContentProbe {
    if (bitmap.width <= 0 || bitmap.height <= 0 || bitmap.isRecycled) {
        return BitmapContentProbe(
            nonBlank = false,
            distinctSamples = 0,
            maxComponent = 0,
            samples = "invalid",
        )
    }
    val samplePoints = listOf(
        0.10f to 0.10f,
        0.50f to 0.10f,
        0.90f to 0.10f,
        0.50f to 0.50f,
        0.10f to 0.90f,
        0.50f to 0.90f,
        0.90f to 0.90f,
    )
    val sampledColors = samplePoints.map { (xFraction, yFraction) ->
        val x = ((bitmap.width - 1) * xFraction).roundToInt().coerceIn(0, bitmap.width - 1)
        val y = ((bitmap.height - 1) * yFraction).roundToInt().coerceIn(0, bitmap.height - 1)
        runCatching { bitmap.getPixel(x, y) }.getOrDefault(0)
    }
    val distinctSamples = sampledColors.distinct().size
    val maxComponent = sampledColors.maxOfOrNull { color ->
        maxOf(
            AndroidColor.alpha(color),
            AndroidColor.red(color),
            AndroidColor.green(color),
            AndroidColor.blue(color),
        )
    } ?: 0
    return BitmapContentProbe(
        nonBlank = distinctSamples > 1 || maxComponent > 24,
        distinctSamples = distinctSamples,
        maxComponent = maxComponent,
        samples = sampledColors.joinToString(separator = ",") { color ->
            String.format(Locale.US, "#%08X", color)
        },
    )
}
