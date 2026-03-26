import { execFile, spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";
import { createImageFrameFromBuffer } from "../frame_provider_support.mjs";
import { appendRecentCaptureEvent } from "../fault_injection.mjs";
import { createCaptureBackendStatus } from "./capture_backend_contract.mjs";
import { JetsonPreviewPublisherStreamParser } from "./jetson_preview_publisher_stream_protocol.mjs";
import {
  isRecoverablePreviewSharedMemoryReadError,
  JetsonPreviewSharedMemoryTransport,
} from "./jetson_preview_shared_memory_transport.mjs";

const CAPTURE_BACKENDS_DIR = path.dirname(fileURLToPath(import.meta.url));
const XR_APP_ROOT = path.resolve(CAPTURE_BACKENDS_DIR, "..", "..", "..");
const UNIFIED_PROJECT_ROOT = path.resolve(XR_APP_ROOT, "..");
const DEFAULT_JETSON_RUNTIME_ROOT = resolvePreferredExistingPath(
  path.resolve(UNIFIED_PROJECT_ROOT, "jetson_runtime"),
  path.resolve(XR_APP_ROOT, "jetson_runtime"),
);
const DEFAULT_JETSON_RUNTIME_APP_PATH = path.resolve(
  DEFAULT_JETSON_RUNTIME_ROOT,
  "app.py",
);
const DEFAULT_JETSON_RUNTIME_CONFIG_PATH = path.resolve(
  DEFAULT_JETSON_RUNTIME_ROOT,
  "config",
  "camera_config.json",
);
const DEFAULT_JETSON_RUNTIME_PYTHON_BIN =
  process.platform === "win32" ? "python" : "python3";
const DEFAULT_COMMAND_MAX_BUFFER_BYTES = 8 * 1024 * 1024;
const PREVIEW_BRIDGE_PROBE_ENABLED_ENV_VAR = "NEVEX_XR_SENDER_BRIDGE_PROBE";
const PREVIEW_BRIDGE_PROBE_TARGET_FRAMES_ENV_VAR =
  "NEVEX_XR_SENDER_BRIDGE_PROBE_TARGET_FRAMES";
const PREVIEW_BRIDGE_PROBE_SUMMARY_PATH_ENV_VAR =
  "NEVEX_XR_SENDER_BRIDGE_PROBE_SUMMARY_PATH";
const DEFAULT_PREVIEW_BRIDGE_PROBE_TARGET_FRAMES = 600;
const PREVIEW_PUBLISHER_STREAM_HEADER_SIZE_BYTES = 10;
const PREVIEW_PUBLISHER_STREAM_HEADER_PREVIEW_BYTES = 16;
const PREVIEW_PUBLISHER_STARTUP_STDERR_PREVIEW_CHARS = 240;
const JETSON_PREVIEW_MAX_PENDING_FRAMES = 1;
const JETSON_PREVIEW_DROP_LOG_INTERVAL_MS = 1000;
const JETSON_PREVIEW_LAST_FRAME_MAX_AGE_MS = 500;
const JETSON_PREVIEW_SOURCE_STALE_MAX_AGE_MS = 1000;
const JETSON_PREVIEW_FRESHNESS_LOG_INTERVAL_MS = 1000;
const REQUIRE_FRESH_FRAMES_ENV_VAR = "NEVEX_XR_REQUIRE_FRESH_FRAMES";
const JETSON_PREVIEW_REQUIRED_FRESH_LAST_FRAME_MAX_AGE_MS = 250;
const JETSON_PREVIEW_REQUIRED_FRESH_SOURCE_MAX_AGE_MS = 250;
const JETSON_PREVIEW_REQUIRED_FRESH_REPEAT_LIMIT = 6;
const LOW_LATENCY_MODE_ENV_VAR = "NEVEX_XR_LOW_LATENCY_MODE";
const SINGLE_EYE_MODE_ENV_VAR = "NEVEX_XR_SINGLE_EYE_MODE";
const PREVIEW_SINGLE_EYE_ENV_VAR = "NEVEX_XR_PREVIEW_SINGLE_EYE";
const FORCE_MAX_FPS_ENV_VAR = "NEVEX_XR_FORCE_MAX_FPS";
const LOW_LATENCY_DEFAULT_FPS_CAP = 30;
const STARTUP_PREFLIGHT_CACHE = new Map();

const HANDLED_SESSION_ACTIONS = new Set([
  "start_recording",
  "stop_recording",
  "ping",
  "run_preflight",
  "show_effective_config",
  "capture_snapshot",
  "select_profile",
]);

export function resetJetsonRuntimeStartupPreflightCacheForTests() {
  STARTUP_PREFLIGHT_CACHE.clear();
}

function resolveStartupPreflightCacheKey(options) {
  return JSON.stringify({
    pythonBin: options.jetsonRuntimePythonBin,
    appPath: options.jetsonRuntimeAppPath,
    configPath: options.jetsonRuntimeConfigPath,
    profile: options.jetsonRuntimeProfile ?? "",
    previewEnabled: Boolean(options.jetsonPreviewEnabled),
  });
}

function cloneJsonValue(value) {
  if (value === undefined) {
    return undefined;
  }

  return JSON.parse(JSON.stringify(value));
}

function readCachedStartupPreflight(cacheKey) {
  if (typeof cacheKey !== "string" || cacheKey.length === 0) {
    return undefined;
  }

  const cachedEntry = STARTUP_PREFLIGHT_CACHE.get(cacheKey);
  if (!cachedEntry) {
    return undefined;
  }

  return {
    report: cloneJsonValue(cachedEntry.report),
    commandDurationMs: cachedEntry.commandDurationMs,
  };
}

function writeCachedStartupPreflight(cacheKey, report, commandDurationMs) {
  if (typeof cacheKey !== "string" || cacheKey.length === 0) {
    return;
  }

  STARTUP_PREFLIGHT_CACHE.set(cacheKey, {
    report: cloneJsonValue(report),
    commandDurationMs:
      typeof commandDurationMs === "number" && Number.isFinite(commandDurationMs)
        ? commandDurationMs
        : undefined,
  });
}

function clearCachedStartupPreflight(cacheKey) {
  if (typeof cacheKey !== "string" || cacheKey.length === 0) {
    return;
  }

  STARTUP_PREFLIGHT_CACHE.delete(cacheKey);
}

export class JetsonRuntimeCaptureBackend {
  constructor(options, dependencies = {}) {
    this.options = normalizeJetsonRuntimeOptions(options);
    this.execFileImpl = dependencies.execFileImpl ?? execFile;
    this.spawnImpl = dependencies.spawnImpl ?? spawn;
    this.nowFn = dependencies.nowFn ?? Date.now;
    this.commandMaxBufferBytes =
      dependencies.commandMaxBufferBytes ?? DEFAULT_COMMAND_MAX_BUFFER_BYTES;
    this.commandQueue = Promise.resolve();

    this.isRunning = false;
    this.startupValidated = false;
    this.captureHealthState = "idle";
    this.gstLaunchPath = undefined;
    this.lastCaptureTimestampMs = undefined;
    this.lastSuccessfulCaptureTimestampMs = undefined;
    this.lastCaptureDurationMs = undefined;
    this.averageCaptureDurationMs = undefined;
    this.effectiveFrameIntervalMs = undefined;
    this.successfulCaptures = 0;
    this.failedCaptures = 0;
    this.attemptedCaptures = 0;
    this.consecutiveFailureCount = 0;
    this.recentRetryAttempts = 0;
    this.currentRetryAttempt = 0;
    this.transientFailureCount = 0;
    this.recoveryCount = 0;
    this.lastRecoveryTime = undefined;
    this.lastTerminalFailureTime = undefined;
    this.recentCaptureEvents = [];
    this.totalSuccessfulCaptureDurationMs = 0;
    this.lastError = undefined;
    this.telemetryUpdatedAtMs = this.nowFn();

    this.profileCatalog = undefined;
    this.profileDescription = undefined;
    this.effectiveConfig = undefined;
    this.lastPreflightReport = undefined;
    this.lastArtifactSummary = undefined;
    this.lastPreviewFramePair = undefined;
    this.previewPublisher = createInitialPreviewPublisherState();
    this.requireFreshFrames = envVarEnabled(REQUIRE_FRESH_FRAMES_ENV_VAR);
    this.previewFreshness = {
      lastImageSignature: undefined,
      lastPreviewFrameId: undefined,
      lastSourceTimestampMs: undefined,
      lastAdvanceLogAtMs: undefined,
      lastRepeatLogAtMs: undefined,
      repeatCount: 0,
      hardStopActive: false,
      lastHardStopReason: undefined,
      awaitingPostControlFreshStart: false,
    };
    this.recordingState = {
      active: false,
      outputPath: undefined,
      startedAtMs: undefined,
      stdout: "",
      stderr: "",
      exitPromise: undefined,
      child: undefined,
      completionHandled: false,
    };
    this.previewBridgeProbe = resolvePreviewBridgeProbe();
    this.startupPreflightCacheKey = resolveStartupPreflightCacheKey(this.options);

    this.status = this.createStatus({
      state: "idle",
      detailText:
        this.options.jetsonPreviewEnabled
          ? "Waiting to start the Jetson runtime preview bridge backend."
          : "Waiting to start the Jetson runtime control bridge backend.",
    });
  }

  createStatus(overrides = {}) {
    const previewEnabled = Boolean(this.options.jetsonPreviewEnabled);
    const activeProfile =
      this.profileDescription ?? this.effectiveConfig?.active_profile;
    const cameraConfig = this.effectiveConfig?.camera;
    const outputConfig = this.effectiveConfig?.output;
    const runtimeConfig = this.effectiveConfig?.runtime;
    const availableProfileNames =
      this.profileCatalog?.profiles?.map((profile) => profile.name) ??
      this.effectiveConfig?.available_profile_names ??
      [];
    const expectedDevices = cameraConfig?.expected_video_devices ?? [];
    const defaultStatus = createCaptureBackendStatus({
      backendType: "jetson",
      backendDisplayName: previewEnabled
        ? "Jetson Runtime Preview Bridge Backend"
        : "Jetson Runtime Control Bridge Backend",
      state: overrides.state ?? this.status?.state ?? "idle",
      detailText: overrides.detailText ?? this.status?.detailText,
      lastCaptureTimestampMs:
        overrides.lastCaptureTimestampMs !== undefined
          ? overrides.lastCaptureTimestampMs
          : this.lastCaptureTimestampMs,
      lastError:
        overrides.lastError !== undefined ? overrides.lastError : this.lastError,
    });

    return {
      ...defaultStatus,
      backend: "jetson",
      leftDevice:
        expectedDevices[0] ??
        this.options.leftCameraDevice ??
        resolveSensorLabel(this.options.leftCameraId, "left"),
      rightDevice:
        expectedDevices[1] ??
        this.options.rightCameraDevice ??
        resolveSensorLabel(this.options.rightCameraId, "right"),
      width:
        (previewEnabled
          ? activeProfile?.input_resolution?.width ?? cameraConfig?.width
          : activeProfile?.output_resolution?.width ?? cameraConfig?.output_width) ??
        this.options.captureWidth,
      height:
        (previewEnabled
          ? activeProfile?.input_resolution?.height ?? cameraConfig?.height
          : activeProfile?.output_resolution?.height ?? cameraConfig?.output_height) ??
        this.options.captureHeight,
      lastCaptureDurationMs: this.lastCaptureDurationMs,
      averageCaptureDurationMs: this.averageCaptureDurationMs,
      effectiveFrameIntervalMs: this.effectiveFrameIntervalMs,
      successfulCaptures: this.successfulCaptures,
      failedCaptures: this.failedCaptures,
      capturesAttempted: this.attemptedCaptures,
      capturesSucceeded: this.successfulCaptures,
      capturesFailed: this.failedCaptures,
      lastSuccessfulCaptureTime: this.lastSuccessfulCaptureTimestampMs,
      consecutiveFailureCount: this.consecutiveFailureCount,
      startupValidated:
        overrides.startupValidated !== undefined
          ? overrides.startupValidated
          : this.startupValidated,
      gstLaunchPath:
        overrides.gstLaunchPath !== undefined
          ? overrides.gstLaunchPath
          : this.gstLaunchPath,
      captureHealthState:
        overrides.captureHealthState !== undefined
          ? overrides.captureHealthState
          : this.captureHealthState,
      captureRetryCount: 0,
      captureRetryDelayMs: 0,
      recentRetryAttempts: this.recentRetryAttempts,
      currentRetryAttempt: this.currentRetryAttempt,
      transientFailureCount: this.transientFailureCount,
      recoveryCount: this.recoveryCount,
      lastRecoveryTime: this.lastRecoveryTime,
      lastTerminalFailureTime: this.lastTerminalFailureTime,
      recentCaptureEvents: this.recentCaptureEvents,
      telemetryUpdatedAtMs:
        overrides.telemetryUpdatedAtMs !== undefined
          ? overrides.telemetryUpdatedAtMs
          : this.telemetryUpdatedAtMs,
      bridgeMode: previewEnabled
        ? "jetson_runtime_preview_bridge"
        : "jetson_runtime_control_plane",
      frameSourceMode: previewEnabled ? "camera" : "control_plane",
      frameSourceName: previewEnabled
        ? "jetson_runtime_preview"
        : "jetson_runtime_bridge",
      previewMaxPendingFrames: JETSON_PREVIEW_MAX_PENDING_FRAMES,
      previewLatestFrameId: this.previewPublisher.latestFrameId,
      previewLastAvailableFrameId: this.previewPublisher.lastAvailableFrameId,
      previewLastConsumedFrameId: this.previewPublisher.lastConsumedFrameId,
      previewPendingFrameWaiterCount: this.previewPublisher.pendingFrameWaiters.length,
      previewSupersededFrameDropCount:
        this.previewPublisher.supersededFrameDropCount,
      previewCaptureTransport: this.previewPublisher.captureTransport,
      previewFallbackActive: this.previewPublisher.fallbackActive,
      previewLiveSourceKind: this.previewPublisher.liveSourceKind,
      previewOutputWidth: this.previewPublisher.previewOutputWidth,
      previewOutputHeight: this.previewPublisher.previewOutputHeight,
      previewJpegQuality: this.previewPublisher.previewJpegQuality,
      previewLowLatencyMode: this.previewPublisher.lowLatencyMode,
      previewSingleEyeMode: this.previewPublisher.singleEyeMode,
      previewRequireFreshFrames: this.requireFreshFrames,
      previewLatestSourceTimestampMs: this.previewPublisher.latestSourceTimestampMs,
      previewLatestSourceAgeAtSenderMs:
        this.previewPublisher.latestSourceAgeAtSenderMs,
      runtimeProfileName: activeProfile?.name,
      runtimeProfileType: activeProfile?.profile_type,
      runtimeProfileDescription: activeProfile?.description,
      defaultProfileName:
        this.profileCatalog?.default_profile_name ??
        this.effectiveConfig?.default_profile_name,
      availableProfileNames,
      leftSensorId:
        activeProfile?.left_sensor_id ?? cameraConfig?.left_sensor_id,
      rightSensorId:
        activeProfile?.right_sensor_id ?? cameraConfig?.right_sensor_id,
      inputWidth: activeProfile?.input_resolution?.width ?? cameraConfig?.width,
      inputHeight: activeProfile?.input_resolution?.height ?? cameraConfig?.height,
      outputWidth:
        activeProfile?.output_resolution?.width ?? cameraConfig?.output_width,
      outputHeight:
        activeProfile?.output_resolution?.height ?? cameraConfig?.output_height,
      outputMode: activeProfile?.output_mode ?? outputConfig?.mode,
      effectiveFps: activeProfile?.fps ?? cameraConfig?.fps,
      recordingContainer:
        activeProfile?.recording_container ?? outputConfig?.recording_container,
      recordDurationSeconds:
        activeProfile?.record_duration_seconds ??
        outputConfig?.record_duration_seconds,
      testDurationSeconds:
        activeProfile?.test_duration_seconds ?? outputConfig?.test_duration_seconds,
      queueMaxSizeBuffers:
        activeProfile?.queue_max_size_buffers ?? cameraConfig?.queue_max_size_buffers,
      outputDirectory: outputConfig?.output_directory,
      recordingActive: this.recordingState.active,
      recordingOutputPath: this.recordingState.outputPath,
      artifactType: this.lastArtifactSummary?.artifact_type,
      artifactPath: this.lastArtifactSummary?.path,
      artifactSizeBytes: this.lastArtifactSummary?.file_size_bytes,
      artifactCapturedAt: this.lastArtifactSummary?.captured_at,
      artifactMetadataSource: this.lastArtifactSummary?.metadata_source,
      preflightOverallStatus: this.lastPreflightReport?.overall_status,
      preflightOk: this.lastPreflightReport?.ok,
      preflightPassCount: this.lastPreflightReport?.pass_count,
      preflightWarnCount: this.lastPreflightReport?.warn_count,
      preflightFailCount: this.lastPreflightReport?.fail_count,
      preflightCriticalFailCount: this.lastPreflightReport?.critical_fail_count,
      systemIsJetson: this.lastPreflightReport?.host?.is_jetson,
      jetpackVersion: this.lastPreflightReport?.host?.jetpack_version,
      l4tVersion: this.lastPreflightReport?.host?.l4t_version,
      projectName: this.effectiveConfig?.project_name,
      configPath: this.effectiveConfig?.config_path ?? this.options.jetsonRuntimeConfigPath,
      gstLaunchBinary: runtimeConfig?.gst_launch_binary,
    };
  }

  updateStatus(overrides = {}) {
    this.telemetryUpdatedAtMs =
      overrides.telemetryUpdatedAtMs !== undefined
        ? overrides.telemetryUpdatedAtMs
        : this.nowFn();
    this.status = this.createStatus(overrides);
  }

  shouldAutoSendFrames() {
    return Boolean(this.options.jetsonPreviewEnabled);
  }

  async start() {
    if (this.isRunning) {
      return;
    }

    if (this.options.jetsonPreviewEnabled && this.requireFreshFrames) {
      console.warn(
        `[sender-preview-freshness] JETSON REQUIRE FRESH FRAMES enabled env=${REQUIRE_FRESH_FRAMES_ENV_VAR} source_age_max_ms=${JETSON_PREVIEW_REQUIRED_FRESH_SOURCE_MAX_AGE_MS} latest_frame_age_max_ms=${JETSON_PREVIEW_REQUIRED_FRESH_LAST_FRAME_MAX_AGE_MS} repeat_limit=${JETSON_PREVIEW_REQUIRED_FRESH_REPEAT_LIMIT}`,
      );
    }

    this.previewPublisher = createInitialPreviewPublisherState();
    this.startupValidated = false;
    this.captureHealthState = "idle";
    this.currentRetryAttempt = 0;
    this.lastError = undefined;
    this.lastPreviewFramePair = undefined;
    this.updateStatus({
      state: "starting",
      detailText: this.options.jetsonPreviewEnabled
        ? "Starting the Jetson runtime preview bridge backend."
        : "Starting the Jetson runtime control bridge backend.",
      lastError: undefined,
    });

    try {
      this.isRunning = true;
      await this.refreshRuntimeIntrospection({
        refreshProfileCatalog: true,
        refreshProfileDescription: true,
      });
      if (
        this.options.jetsonRunPreflightOnStart &&
        this.options.jetsonPreviewEnabled
      ) {
        const cachedStartupPreflight = readCachedStartupPreflight(
          this.startupPreflightCacheKey,
        );
        if (cachedStartupPreflight) {
          this.applyPreflightReport(cachedStartupPreflight.report, {
            commandDurationMs: cachedStartupPreflight.commandDurationMs,
          });
        }
      }
      if (this.options.jetsonPreviewEnabled) {
        await this.startPreviewPublisher({
          reason: "startup",
        });
      }

      this.captureHealthState = resolveHealthStateFromBridge(this);
      this.startupValidated =
        this.lastPreflightReport?.ok ?? Boolean(this.effectiveConfig);
      this.updateStatus({
        state: "running",
        detailText:
          this.options.jetsonPreviewEnabled && this.previewPublisher.statusText
            ? this.previewPublisher.statusText
            : buildBridgeStatusText(this),
        lastError: undefined,
        startupValidated: this.startupValidated,
      });
    } catch (error) {
      await this.stopPreviewPublisher({
        reason: "startup_failure",
        rejectPendingWaiters: true,
      }).catch(() => {});
      this.destroyPreviewSharedMemoryTransport();
      const message = error instanceof Error ? error.message : String(error);
      this.isRunning = false;
      this.startupValidated = false;
      this.captureHealthState = "terminal_failure";
      this.lastTerminalFailureTime = this.nowFn();
      this.lastError = message;
      this.updateStatus({
        state: "error",
        detailText: message,
        lastError: message,
      });
      throw error;
    }
  }

  async stop() {
    if (this.recordingState.active) {
      await this.stopRecording().catch(() => {});
    }

    await this.stopPreviewPublisher({
      reason: "bridge_stop",
      rejectPendingWaiters: true,
    }).catch(() => {});
    this.destroyPreviewSharedMemoryTransport();
    this.isRunning = false;
    this.captureHealthState = "idle";
    this.currentRetryAttempt = 0;
    this.lastPreviewFramePair = undefined;
    this.previewBridgeProbe?.flushSummary();
    this.updateStatus({
      state: "stopped",
      detailText: this.options.jetsonPreviewEnabled
        ? "Jetson runtime preview bridge backend stopped."
        : "Jetson runtime control bridge backend stopped.",
    });
  }

  getStatus() {
    return this.status;
  }

  resetPreviewBacklog(options = {}) {
    if (!this.options.jetsonPreviewEnabled) {
      return;
    }

    this.previewPublisher.latestFramePayload = undefined;
    this.previewPublisher.latestSourceTimestampMs = undefined;
    this.previewPublisher.latestSourceTimestampLabel = undefined;
    this.previewPublisher.latestSourceAgeAtSenderMs = undefined;
    this.previewPublisher.lastConsumedFrameId = Math.max(
      this.previewPublisher.lastConsumedFrameId ?? 0,
      this.previewPublisher.latestFrameId ?? 0,
    );
    if (
      typeof options.reason === "string" &&
      (options.reason === "control_change" || options.reason === "gain_change")
    ) {
      this.previewFreshness.awaitingPostControlFreshStart = true;
    }
    if (typeof options.reason === "string" && options.reason.length > 0) {
      console.warn(
        `[sender-preview-latency] reset preview backlog reason=${options.reason} preview_frame_id=${
          options.previewFrameId ?? "-"
        } capture_ts_ms=${options.captureTsMs ?? "-"}`,
      );
    }
  }

  async captureStereoPair() {
    if (!this.options.jetsonPreviewEnabled) {
      throw new Error(
        "Jetson runtime control bridge backend does not emit live stereo_frame payloads unless jetsonPreviewEnabled is true.",
      );
    }
    if (!this.isRunning || this.status.state !== "running") {
      throw new Error(
        this.status.lastError ??
          "Jetson runtime preview bridge backend is not running.",
      );
    }

    const startedAtMs = this.nowFn();
    this.attemptedCaptures += 1;
    this.updateStatus({
      state: "running",
      detailText: buildBridgePreviewLifecycleText(
        this,
        this.recordingState.active
          ? "Jetson preview unavailable while stereo recording is active."
          : "Waiting for Jetson preview publisher frame.",
      ),
      lastError: undefined,
    });

    try {
      const previewFramePair = await this.waitForNextPreviewFramePair();
      this.lastPreviewFramePair = previewFramePair;
      this.recordCaptureSuccess({
        captureDurationMs: this.nowFn() - startedAtMs,
        recoverySummary:
          "Jetson persistent preview recovered after the previous bridge capture failure.",
      });
      this.updateStatus({
        state: "running",
        detailText: this.previewPublisher.statusText,
        lastError: undefined,
      });
      return previewFramePair;
    } catch (error) {
      this.recordCaptureFailure({
        error,
        captureDurationMs: this.nowFn() - startedAtMs,
        summaryPrefix: "Jetson preview publisher frame failed",
      });
      throw error;
    }
  }

  async handleControlCommand(command) {
    if (command?.type === "settings_patch") {
      return this.handleSettingsPatch(command.payload?.changes ?? {});
    }

    if (command?.type === "operator_control_command") {
      return this.handleOperatorControlCommand(command.payload);
    }

    if (command?.type === "operator_snapshot_command") {
      return this.handleOperatorSnapshotCommand();
    }

    if (command?.type === "session_command") {
      return this.handleSessionCommand(command.payload ?? {});
    }

    return { handled: false };
  }

  async handleSettingsPatch(changes) {
    if (typeof changes.recordingEnabled !== "boolean") {
      return { handled: false };
    }

    if (changes.recordingEnabled) {
      await this.startRecording();
    } else {
      await this.stopRecording();
    }

    return {
      handled: true,
      refreshCapabilities: false,
      statusText: this.status.detailText,
    };
  }

  async handleOperatorControlCommand(payload) {
    const changes =
      payload === undefined
        ? {}
        : ensureObjectPayload(payload, "operator control payload");
    const previewCommand = {
      type: "control",
    };

    if (changes.mode !== undefined) {
      previewCommand.mode = changes.mode;
    }
    if (changes.brightness !== undefined) {
      previewCommand.brightness = changes.brightness;
    }
    if (changes.gain !== undefined) {
      previewCommand.gain = changes.gain;
    }
    if (changes.edge_threshold !== undefined) {
      previewCommand.edge_threshold = changes.edge_threshold;
    }

    await this.executePreviewPublisherLiveCommand(previewCommand, {
      logLabel: "control",
    });

    return {
      handled: true,
      refreshCapabilities: false,
      statusText: "Jetson operator controls forwarded to preview publisher.",
    };
  }

  async handleOperatorSnapshotCommand() {
    await this.executePreviewPublisherLiveCommand(
      {
        type: "snapshot",
      },
      {
        logLabel: "snapshot",
      },
    );

    return {
      handled: true,
      refreshCapabilities: false,
      statusText: "Jetson live snapshot requested.",
    };
  }

  async handleSessionCommand(payload) {
    const action = payload.action;
    if (!HANDLED_SESSION_ACTIONS.has(action)) {
      return { handled: false };
    }

    switch (action) {
      case "start_recording":
        await this.startRecording();
        break;
      case "stop_recording":
        await this.stopRecording();
        break;
      case "ping":
        await this.ping();
        break;
      case "run_preflight":
        await this.runPreflight();
        break;
      case "show_effective_config":
        await this.refreshRuntimeIntrospection({
          refreshProfileCatalog: false,
          refreshProfileDescription: true,
        });
        this.updateStatus({
          state: "running",
          detailText: buildBridgeStatusText(this),
          lastError: undefined,
        });
        break;
      case "capture_snapshot":
        await this.captureSnapshot();
        break;
      case "select_profile":
        await this.selectProfile(payload.profileName);
        break;
    }

    return {
      handled: true,
      refreshCapabilities: action === "select_profile" || action === "ping",
      statusText: this.status.detailText,
    };
  }

  async ping() {
    await this.refreshRuntimeIntrospection({
      refreshProfileCatalog: false,
      refreshProfileDescription: true,
    });
    this.updateStatus({
      state: "running",
      detailText: `Jetson bridge ping ok. ${buildBridgeStatusText(this)}`,
      lastError: undefined,
    });
  }

  async selectProfile(profileName) {
    if (typeof profileName !== "string" || profileName.trim().length === 0) {
      throw new Error(
        "session_command.select_profile requires a non-empty payload.profileName.",
      );
    }

    this.assertActionAllowedWhileRecording("select a Jetson runtime profile");
    this.options.jetsonRuntimeProfile = profileName.trim();
    this.lastPreviewFramePair = undefined;
    await this.runWithPreviewPublisherReleased(
      "profile switch",
      async () => {
        await this.refreshRuntimeIntrospection({
          refreshProfileCatalog: true,
          refreshProfileDescription: true,
        });
      },
      {
        restartAfter: true,
      },
    );
    this.captureHealthState = resolveHealthStateFromBridge(this);
    this.updateStatus({
      state: "running",
      detailText: this.options.jetsonPreviewEnabled
        ? this.previewPublisher.statusText
        : buildBridgeStatusText(this),
      lastError: undefined,
    });
  }

  async runPreflight() {
    this.assertActionAllowedWhileRecording("run Jetson preflight");
    const commandStartedAtMs = this.nowFn();
    const result = await this.runWithPreviewPublisherReleased(
      "preflight",
      async () =>
        this.executeJsonCommand(
          ["--mode", "preflight", "--json", ...this.buildProfileArgs()],
          {
            description: "Jetson runtime preflight",
            allowNonZeroWithJson: true,
          },
        ),
      {
        restartAfter: true,
      },
    );
    const report = ensureObjectPayload(result.payload, "preflight report");
    const commandDurationMs = this.nowFn() - commandStartedAtMs;
    const appliedReport = this.applyPreflightReport(report, {
      commandDurationMs,
    });
    if (
      appliedReport.ok === true ||
      appliedReport.overall_status === "warn"
    ) {
      writeCachedStartupPreflight(
        this.startupPreflightCacheKey,
        appliedReport,
        commandDurationMs,
      );
    } else {
      clearCachedStartupPreflight(this.startupPreflightCacheKey);
    }
    return appliedReport;
  }

  applyPreflightReport(report, options = {}) {
    const normalizedReport = ensureObjectPayload(report, "preflight report");
    const clonedReport = cloneJsonValue(normalizedReport);
    this.lastPreflightReport = clonedReport;
    this.gstLaunchPath =
      this.effectiveConfig?.runtime?.gst_launch_binary ??
      this.status.gstLaunchPath ??
      undefined;
    this.startupValidated = clonedReport.ok;
    this.captureHealthState = resolveHealthStateFromBridge(this);
    this.lastError =
      clonedReport.ok || clonedReport.overall_status === "warn"
        ? undefined
        : `Jetson preflight reported ${clonedReport.overall_status}.`;
    this.lastTerminalFailureTime =
      clonedReport.ok || clonedReport.overall_status === "warn"
        ? this.lastTerminalFailureTime
        : this.nowFn();
    if (
      typeof options.commandDurationMs === "number" &&
      Number.isFinite(options.commandDurationMs)
    ) {
      this.lastCaptureDurationMs = options.commandDurationMs;
    }
    this.updateStatus({
      state: "running",
      detailText: this.options.jetsonPreviewEnabled
        ? this.previewPublisher.statusText
        : buildBridgeStatusText(this),
      lastError: this.lastError,
      startupValidated: this.startupValidated,
      captureHealthState: this.captureHealthState,
    });
    return clonedReport;
  }

  async refreshRuntimeIntrospection(options = {}) {
    if (options.refreshProfileCatalog) {
      this.profileCatalog = ensureObjectPayload(
        (
          await this.executeJsonCommand(
            ["--list-profiles", "--json"],
            {
              description: "Jetson profile listing",
            },
          )
        ).payload,
        "profile listing",
      );
    }

    this.effectiveConfig = ensureObjectPayload(
      (
        await this.executeJsonCommand(
          ["--show-effective-config", "--json", ...this.buildProfileArgs()],
          {
            description: "Jetson effective config",
          },
        )
      ).payload,
      "effective config",
    );
    this.gstLaunchPath = this.effectiveConfig?.runtime?.gst_launch_binary;

    if (options.refreshProfileDescription) {
      const activeProfileName = this.effectiveConfig?.active_profile?.name;
      if (typeof activeProfileName === "string" && activeProfileName.length > 0) {
        this.profileDescription = ensureObjectPayload(
          (
            await this.executeJsonCommand(
              ["--describe-profile", activeProfileName, "--json"],
              {
                description: "Jetson profile description",
              },
            )
          ).payload,
          "profile description",
        );
      }
    }

    this.effectiveFrameIntervalMs = resolveEffectiveFrameIntervalMs(
      this.effectiveConfig,
      this.profileDescription,
    );
  }

  async captureSnapshot() {
    this.assertActionAllowedWhileRecording("capture a Jetson stereo snapshot");
    const startedAtMs = this.nowFn();
    this.attemptedCaptures += 1;
    this.updateStatus({
      state: "running",
      detailText: "Running Jetson stereo snapshot action.",
      lastError: undefined,
    });

    try {
      const result = await this.runWithPreviewPublisherReleased(
        "snapshot",
        async () =>
          this.executeJsonCommand(
            ["--mode", "stereo-snapshot", "--json", ...this.buildProfileArgs()],
            {
              description: "Jetson stereo snapshot",
            },
          ),
        {
          restartAfter: true,
        },
      );
      const artifactSummary = ensureObjectPayload(
        result.payload,
        "snapshot artifact summary",
      );
      this.recordCaptureSuccess({
        artifactSummary,
        captureDurationMs: this.nowFn() - startedAtMs,
        recoverySummary:
          "Jetson stereo snapshot recovered after the previous bridge capture failure.",
      });
      this.updateStatus({
        state: "running",
        detailText: buildBridgeArtifactText("snapshot", artifactSummary),
        lastError: undefined,
      });
      return artifactSummary;
    } catch (error) {
      this.recordCaptureFailure({
        error,
        captureDurationMs: this.nowFn() - startedAtMs,
        summaryPrefix: "Jetson stereo snapshot failed",
      });
      throw error;
    }
  }

  async startRecording() {
    if (this.recordingState.active && this.recordingState.child) {
      this.updateStatus({
        state: "running",
        detailText: buildBridgeRecordingText(this, "Recording is already active."),
        lastError: undefined,
      });
      return;
    }

    await this.stopPreviewPublisher({
      reason: "recording_active",
    });
    await this.commandQueue;

    const args = [
      this.options.jetsonRuntimeAppPath,
      ...this.buildConfigArgs(),
      "--mode",
      "stereo-record",
      "--json",
      ...this.buildProfileArgs(),
    ];
    const child = this.spawnImpl(this.options.jetsonRuntimePythonBin, args, {
      cwd: this.options.jetsonRuntimeWorkingDirectory,
      stdio: ["ignore", "pipe", "pipe"],
      env: process.env,
    });
    if (!child || typeof child !== "object") {
      throw new Error("Failed to start the Jetson stereo-record process.");
    }

    let stdout = "";
    let stderr = "";
    const startedAtMs = this.nowFn();
    const outputDirectory =
      this.effectiveConfig?.output?.output_directory ??
      path.dirname(this.options.jetsonRuntimeConfigPath);

    if (child.stdout) {
      child.stdout.setEncoding("utf8");
      child.stdout.on("data", (chunk) => {
        stdout += chunk;
        this.recordingState.stdout = stdout;
      });
    }
    if (child.stderr) {
      child.stderr.setEncoding("utf8");
      child.stderr.on("data", (chunk) => {
        stderr += chunk;
        this.recordingState.stderr = stderr;
      });
    }

    const exitPromise = new Promise((resolve, reject) => {
      child.once("error", reject);
      child.once("close", (code, signal) => {
        resolve({
          code,
          signal,
          stdout,
          stderr,
          elapsedMs: this.nowFn() - startedAtMs,
        });
      });
    });
    exitPromise
      .then((completion) => {
        this.recordingState.completionHandled = true;
        if (this.recordingState.child !== child) {
          return;
        }

        this.recordingState = {
          active: false,
          outputPath: undefined,
          startedAtMs: undefined,
          stdout: "",
          stderr: "",
          child: undefined,
          exitPromise: undefined,
          completionHandled: false,
        };

        const artifactSummary = tryParseJsonPayload(completion.stdout);
        if (artifactSummary) {
          this.recordCaptureSuccess({
            artifactSummary,
            captureDurationMs: completion.elapsedMs,
            recoverySummary:
              "Jetson stereo recording recovered after the previous bridge capture failure.",
          });
          this.updateStatus({
            state: "running",
            detailText: buildBridgeArtifactText("recording", artifactSummary),
            lastError: undefined,
          });
          return;
        }

        if (completion.code === 0) {
          this.updateStatus({
            state: "running",
            detailText:
              sanitizeText(completion.stderr) || "Jetson recording stopped.",
            lastError: undefined,
          });
          return;
        }

        const message = createCommandFailureMessage(
          "Jetson stereo recording",
          completion.code,
          sanitizeText(completion.stderr || completion.stdout),
        );
        this.recordCaptureFailure({
          error: new Error(message),
          captureDurationMs: completion.elapsedMs,
          summaryPrefix: "Jetson stereo recording failed",
        });
      })
      .catch((error) => {
        this.recordingState.completionHandled = true;
        if (this.recordingState.child !== child) {
          return;
        }

        this.recordingState = {
          active: false,
          outputPath: undefined,
          startedAtMs: undefined,
          stdout: "",
          stderr: "",
          child: undefined,
          exitPromise: undefined,
          completionHandled: false,
        };
        this.recordCaptureFailure({
          error,
          captureDurationMs: this.nowFn() - startedAtMs,
          summaryPrefix: "Jetson stereo recording failed",
        });
      });

    this.recordingState = {
      active: true,
      outputPath: outputDirectory,
      startedAtMs,
      stdout,
      stderr,
      child,
      exitPromise,
      completionHandled: false,
    };
    this.updateStatus({
      state: "running",
      detailText: buildBridgeRecordingText(
        this,
        "Jetson stereo recording started. Preview publisher released camera ownership.",
      ),
      lastError: undefined,
    });
  }

  async stopRecording() {
    if (!this.recordingState.active || !this.recordingState.child) {
      this.updateStatus({
        state: "running",
        detailText: "Jetson stereo recording is not active.",
        lastError: undefined,
      });
      return undefined;
    }

    const activeRecording = this.recordingState;
    const child = activeRecording.child;

    try {
      child.kill("SIGINT");
    } catch (error) {
      if (child.exitCode === null && child.signalCode === null) {
        throw error;
      }
    }

    const completion = await activeRecording.exitPromise;
    try {
      if (activeRecording.completionHandled) {
        const handledArtifactSummary = tryParseJsonPayload(completion.stdout);
        if (handledArtifactSummary) {
          return handledArtifactSummary;
        }

        if (completion.code === 0) {
          return undefined;
        }

        throw new Error(
          createCommandFailureMessage(
            "Jetson stereo recording",
            completion.code,
            sanitizeText(completion.stderr || completion.stdout),
          ),
        );
      }

      if (this.recordingState.child !== undefined) {
        this.recordingState = {
          active: false,
          outputPath: undefined,
          startedAtMs: undefined,
          stdout: "",
          stderr: "",
          child: undefined,
          exitPromise: undefined,
          completionHandled: false,
        };
      }

      const artifactSummary = tryParseJsonPayload(completion.stdout);
      if (artifactSummary) {
        this.recordCaptureSuccess({
          artifactSummary,
          captureDurationMs: completion.elapsedMs,
          recoverySummary:
            "Jetson stereo recording recovered after the previous bridge capture failure.",
        });
        this.updateStatus({
          state: "running",
          detailText: buildBridgeArtifactText("recording", artifactSummary),
          lastError: undefined,
        });
        return artifactSummary;
      }

      const stderrText = sanitizeText(completion.stderr);
      if (completion.code === 0) {
        this.updateStatus({
          state: "running",
          detailText: stderrText.length > 0 ? stderrText : "Jetson recording stopped.",
          lastError: undefined,
        });
        return undefined;
      }

      const message = createCommandFailureMessage(
        "Jetson stereo recording",
        completion.code,
        stderrText || sanitizeText(completion.stdout),
      );
      this.recordCaptureFailure({
        error: new Error(message),
        captureDurationMs: completion.elapsedMs,
        summaryPrefix: "Jetson stereo recording failed",
      });
      throw new Error(message);
    } finally {
      await this.restartPreviewPublisherIfEnabled("recording stop");
    }
  }

  assertActionAllowedWhileRecording(actionDescription) {
    if (!this.recordingState.active) {
      return;
    }

    throw new Error(
      `Cannot ${actionDescription} while Jetson stereo recording is active.`,
    );
  }

  async runWithPreviewPublisherReleased(reason, action, options = {}) {
    const restartAfter =
      options.restartAfter !== undefined ? Boolean(options.restartAfter) : true;
    if (!this.options.jetsonPreviewEnabled) {
      return action();
    }

    await this.stopPreviewPublisher({
      reason,
    });

    let result;
    let actionError;
    try {
      result = await action();
    } catch (error) {
      actionError = error;
    }

    if (restartAfter && this.isRunning && !this.recordingState.active) {
      await this.startPreviewPublisher({
        reason: `${reason}_restart`,
      }).catch((restartError) => {
        const message =
          restartError instanceof Error
            ? restartError.message
            : String(restartError);
        this.lastError = message;
        this.captureHealthState = "terminal_failure";
        this.lastTerminalFailureTime = this.nowFn();
        this.updateStatus({
          state: "running",
          detailText: buildBridgePreviewLifecycleText(
            this,
            `Jetson preview publisher restart failed after ${reason}. ${message}`,
          ),
          lastError: message,
          captureHealthState: this.captureHealthState,
        });
        if (actionError === undefined && options.restartFailureIsFatal) {
          actionError = restartError;
        }
      });
    }

    if (actionError !== undefined) {
      throw actionError;
    }

    return result;
  }

  async executePreviewPublisherLiveCommand(command, options = {}) {
    if (!this.options.jetsonPreviewEnabled) {
      throw new Error("Jetson preview publisher live control path is disabled.");
    }

    const child = this.previewPublisher.child;
    const stdin = child?.stdin;
    if (
      !child ||
      !stdin ||
      stdin.destroyed === true ||
      stdin.writableEnded === true
    ) {
      throw new Error("Jetson preview publisher is not running.");
    }

    const serializedCommand = `${JSON.stringify(command)}\n`;
    const logLabel =
      typeof options.logLabel === "string" && options.logLabel.length > 0
        ? options.logLabel
        : command?.type ?? "unknown";

    await new Promise((resolve, reject) => {
      let settled = false;

      const settleResolve = () => {
        if (settled) {
          return;
        }
        settled = true;
        stdin.off("error", handleWriteError);
        resolve();
      };

      const settleReject = (error) => {
        if (settled) {
          return;
        }
        settled = true;
        stdin.off("error", handleWriteError);
        reject(error);
      };

      const handleWriteError = (error) => {
        settleReject(error instanceof Error ? error : new Error(String(error)));
      };

      stdin.once("error", handleWriteError);
      stdin.write(serializedCommand, "utf8", (error) => {
        if (error) {
          settleReject(error);
          return;
        }
        settleResolve();
      });
    }).then(
      () => {
        console.log(
          `JETSON CONTROL FORWARDED TO PREVIEW type=${logLabel} bytes=${Buffer.byteLength(
            serializedCommand,
            "utf8",
          )}`,
        );
      },
      (error) => {
        const message = error instanceof Error ? error.message : String(error);
        console.warn(
          `JETSON CONTROL FORWARD FAILED type=${logLabel} error=${message}`,
        );
        throw error;
      },
    );
  }

  async startPreviewPublisher(options = {}) {
    if (!this.options.jetsonPreviewEnabled || this.recordingState.active) {
      return;
    }
    if (this.previewPublisher.child) {
      return;
    }

    const sharedMemoryTransport = this.ensurePreviewSharedMemoryTransport();
    const args = [
      this.options.jetsonRuntimeAppPath,
      ...this.buildConfigArgs(),
      "--mode",
      "stereo-preview-publisher",
      "--json",
      "--skip-startup-preflight",
      "--preview-publish-fps",
      String(resolvePreviewPublisherFps(this)),
      ...sharedMemoryTransport.buildPublisherArgs(),
      ...this.buildProfileArgs(),
    ];
    const child = this.spawnImpl(this.options.jetsonRuntimePythonBin, args, {
      cwd: this.options.jetsonRuntimeWorkingDirectory,
      stdio: ["pipe", "pipe", "pipe"],
      env: buildPreviewPublisherChildEnv(),
    });
    if (!child || typeof child !== "object") {
      throw new Error("Failed to start the Jetson preview publisher process.");
    }

    let resolveStartup;
    let rejectStartup;
    const startupPromise = new Promise((resolve, reject) => {
      resolveStartup = resolve;
      rejectStartup = reject;
    });
    const exitPromise = new Promise((resolve) => {
      child.once("close", (code, signal) => {
        resolve({
          code,
          signal,
        });
      });
    });
    const startupReason =
      typeof options.reason === "string" && options.reason.length > 0
        ? options.reason
        : "startup";
    const startupStartedAtMs = this.nowFn();
    const startupTimeoutMs = resolvePreviewStartupTimeoutMs(this);

    this.previewPublisher = {
      ...this.previewPublisher,
      child,
      exitPromise,
      stderrBuffer: "",
      state: "starting",
      statusText: "Starting Jetson preview publisher.",
      intentionalStopReason: undefined,
      startupReady: false,
      resolveStartup,
      rejectStartup,
      startupPromise,
      sharedMemoryTransport,
      latestFramePayload: undefined,
      latestFrameId: 0,
      lastConsumedFrameId: 0,
      startupReason,
      startupStartedAtMs,
      startupTimeoutMs,
      startupStdoutBytesReceived: 0,
      startupFirstStdoutAtMs: undefined,
      startupFirstStdoutByteLength: undefined,
      startupFirstStdoutHeaderText: undefined,
      startupFirstParsedEventAtMs: undefined,
      startupFirstParsedEventType: undefined,
      startupFirstParsedPreviewState: undefined,
      startupFirstParsedStatusText: undefined,
      startupFirstStderrAtMs: undefined,
      startupStderrBytesReceived: 0,
      stderrRelayCarryover: "",
    };
    this.previewFreshness = {
      ...this.previewFreshness,
      lastImageSignature: undefined,
      lastPreviewFrameId: undefined,
      lastSourceTimestampMs: undefined,
      lastAdvanceLogAtMs: undefined,
      lastRepeatLogAtMs: undefined,
      repeatCount: 0,
      hardStopActive: false,
      lastHardStopReason: undefined,
    };
    this.updateStatus({
      state: "running",
      detailText: buildBridgePreviewLifecycleText(
        this,
        this.previewPublisher.statusText,
      ),
      lastError: undefined,
    });

    if (child.stdout) {
      child.stdout.on("data", (chunk) => {
        this.recordPreviewPublisherStdoutChunk(chunk);
        this.handlePreviewPublisherStdoutChunk(chunk);
      });
    }
    if (child.stderr) {
      child.stderr.setEncoding("utf8");
      child.stderr.on("data", (chunk) => {
        this.recordPreviewPublisherStderrChunk(chunk);
        this.previewPublisher.stderrBuffer += chunk;
        this.relayPreviewPublisherDiagnosticStderr(chunk);
      });
    }
    child.once("error", (error) => {
      if (!this.previewPublisher.startupReady) {
        this.previewPublisher.rejectStartup?.(error);
      }
      void this.handlePreviewPublisherUnexpectedExit(error);
    });
    child.once("close", (code, signal) => {
      void this.handlePreviewPublisherProcessExit(code, signal);
    });

    let startupTimeoutHandle;
    try {
      await Promise.race([
        startupPromise,
        new Promise((_, reject) => {
          startupTimeoutHandle = setTimeout(() => {
            const diagnostics = buildPreviewPublisherStartupDiagnostics(this);
            console.warn(
              `[sender-preview-startup] startup timeout after ${startupTimeoutMs}ms: ${diagnostics}`,
            );
            reject(
              new Error(
                `Jetson preview publisher did not report startup readiness within ${startupTimeoutMs}ms. ${diagnostics}`,
              ),
            );
          }, startupTimeoutMs);
          startupTimeoutHandle.unref?.();
        }),
      ]);
    } finally {
      if (startupTimeoutHandle) {
        clearTimeout(startupTimeoutHandle);
      }
    }
  }

  async stopPreviewPublisher(options = {}) {
    if (!this.options.jetsonPreviewEnabled) {
      return;
    }

    const reason = options.reason ?? "preview_stop";
    const child = this.previewPublisher.child;
    this.previewPublisher.intentionalStopReason = reason;
    this.previewPublisher.state = resolvePreviewPublisherLifecycleState(reason);
    this.previewPublisher.statusText = resolvePreviewPublisherStopText(
      this,
      reason,
    );

    if (options.updateStatus !== false) {
      const captureHealthState =
        reason === "recording_active" ? "idle" : this.captureHealthState;
      this.captureHealthState = captureHealthState;
      this.updateStatus({
        state: "running",
        detailText: buildBridgePreviewLifecycleText(
          this,
          this.previewPublisher.statusText,
        ),
        lastError:
          reason === "recording_active" ? undefined : this.status.lastError,
        captureHealthState,
      });
    }

    if (!child) {
      if (options.rejectPendingWaiters) {
        this.rejectPendingPreviewFrameWaiters(
          new Error(this.previewPublisher.statusText),
        );
      }
      return;
    }

    try {
      child.kill("SIGINT");
    } catch (error) {
      if (child.exitCode === null && child.signalCode === null) {
        throw error;
      }
    }

    const exitPromise = this.previewPublisher.exitPromise;
    await exitPromise.catch(() => {});
    if (options.rejectPendingWaiters) {
      this.rejectPendingPreviewFrameWaiters(
        new Error(this.previewPublisher.statusText),
      );
    }
  }

  async restartPreviewPublisherIfEnabled(reason) {
    if (!this.options.jetsonPreviewEnabled || !this.isRunning || this.recordingState.active) {
      return;
    }

    await this.startPreviewPublisher({
      reason,
    }).catch((error) => {
      const message = error instanceof Error ? error.message : String(error);
      this.lastError = message;
      this.captureHealthState = "terminal_failure";
      this.lastTerminalFailureTime = this.nowFn();
      this.updateStatus({
        state: "running",
        detailText: buildBridgePreviewLifecycleText(
          this,
          `Jetson preview publisher restart failed after ${reason}. ${message}`,
        ),
        lastError: message,
        captureHealthState: this.captureHealthState,
      });
    });
  }

  ensurePreviewSharedMemoryTransport() {
    if (this.previewPublisher.sharedMemoryTransport) {
      return this.previewPublisher.sharedMemoryTransport;
    }

    const transport = JetsonPreviewSharedMemoryTransport.create();
    this.previewPublisher.sharedMemoryTransport = transport;
    return transport;
  }

  destroyPreviewSharedMemoryTransport() {
    try {
      this.previewPublisher.sharedMemoryTransport?.close();
    } catch {}
    this.previewPublisher.sharedMemoryTransport = undefined;
  }

  handleRecoverablePreviewFrameReadError(error) {
    if (!isRecoverablePreviewSharedMemoryReadError(error)) {
      return false;
    }

    this.previewPublisher.state = "degraded";
    this.previewPublisher.statusText =
      "Jetson preview dropped a stale shared-memory frame and is waiting for a fresher synchronized frame pair.";
    this.captureHealthState = "retrying";
    this.updateStatus({
      state: "running",
      detailText: buildBridgePreviewLifecycleText(
        this,
        this.previewPublisher.statusText,
      ),
      lastError: undefined,
      captureHealthState: this.captureHealthState,
    });
    return true;
  }

  resolvePreviewPayloadSourceTiming(framePayload) {
    if (!framePayload || typeof framePayload !== "object") {
      return {
        sourceTimestampMs: undefined,
        sourceTimestampLabel: undefined,
        sourceAgeAtSenderMs: undefined,
        senderReceivedAtMs: undefined,
      };
    }

    const senderReceivedAtMs =
      typeof framePayload.sender_received_at_ms === "number" &&
      Number.isFinite(framePayload.sender_received_at_ms)
        ? Math.max(0, Math.round(framePayload.sender_received_at_ms))
        : undefined;

    const sourceCandidates = [
      ["capture_ts_ms", framePayload.capture_ts_ms],
      ["capture_pts_ms", framePayload.capture_pts_ms],
      ["preview_received_ms", framePayload.preview_received_ms],
      ["timestamp_ms", framePayload.timestamp_ms],
      ["left.captured_at", framePayload.left?.captured_at],
      ["right.captured_at", framePayload.right?.captured_at],
      ["left.received_at_ms", framePayload.left?.received_at_ms],
      ["right.received_at_ms", framePayload.right?.received_at_ms],
    ];

    let sourceTimestampMs;
    let sourceTimestampLabel;
    for (const [label, value] of sourceCandidates) {
      if (typeof value === "number" && Number.isFinite(value)) {
        sourceTimestampMs = Math.max(0, Math.round(value));
        sourceTimestampLabel = label;
        break;
      }
    }

    const sourceAgeAtSenderMs =
      typeof senderReceivedAtMs === "number" &&
      typeof sourceTimestampMs === "number" &&
      senderReceivedAtMs >= sourceTimestampMs
        ? Math.max(0, senderReceivedAtMs - sourceTimestampMs)
        : undefined;

    return {
      sourceTimestampMs,
      sourceTimestampLabel,
      sourceAgeAtSenderMs,
      senderReceivedAtMs,
    };
  }

  resolvePreviewFreshnessPolicy() {
    if (this.requireFreshFrames) {
      return {
        maxLatestFrameAgeMs: JETSON_PREVIEW_REQUIRED_FRESH_LAST_FRAME_MAX_AGE_MS,
        maxSourceAgeMs: JETSON_PREVIEW_REQUIRED_FRESH_SOURCE_MAX_AGE_MS,
        repeatLimit: JETSON_PREVIEW_REQUIRED_FRESH_REPEAT_LIMIT,
      };
    }

    return {
      maxLatestFrameAgeMs: JETSON_PREVIEW_LAST_FRAME_MAX_AGE_MS,
      maxSourceAgeMs: JETSON_PREVIEW_SOURCE_STALE_MAX_AGE_MS,
      repeatLimit: Number.POSITIVE_INFINITY,
    };
  }

  dropRejectedPreviewFrame(frameId) {
    if (typeof frameId === "number" && Number.isFinite(frameId)) {
      this.previewPublisher.lastConsumedFrameId = Math.max(
        this.previewPublisher.lastConsumedFrameId ?? 0,
        Math.max(0, Math.round(frameId)),
      );
    }
    this.previewPublisher.latestFramePayload = undefined;
    this.previewPublisher.latestSourceTimestampMs = undefined;
    this.previewPublisher.latestSourceTimestampLabel = undefined;
    this.previewPublisher.latestSourceAgeAtSenderMs = undefined;
  }

  maybeExpirePreviewFramePayload(framePayload, frameId) {
    const {
      sourceTimestampMs,
      sourceTimestampLabel,
      sourceAgeAtSenderMs,
      senderReceivedAtMs,
    } = this.resolvePreviewPayloadSourceTiming(framePayload);
    const nowMs = this.nowFn();
    const latestFrameAgeMs =
      typeof senderReceivedAtMs === "number" && nowMs >= senderReceivedAtMs
        ? Math.max(0, nowMs - senderReceivedAtMs)
        : undefined;
    const freshnessPolicy = this.resolvePreviewFreshnessPolicy();

    let reason;
    if (
      typeof sourceAgeAtSenderMs === "number" &&
      sourceAgeAtSenderMs >= freshnessPolicy.maxSourceAgeMs
    ) {
      reason = "source_age";
    } else if (
      typeof latestFrameAgeMs === "number" &&
      latestFrameAgeMs >= freshnessPolicy.maxLatestFrameAgeMs
    ) {
      reason = "latest_age";
    }

    if (!reason) {
      return false;
    }

    this.dropRejectedPreviewFrame(frameId);
    this.previewFreshness.hardStopActive = true;
    this.previewFreshness.lastHardStopReason = reason;
    console.warn(
      `[sender-preview-freshness] JETSON LAST FRAME EXPIRED reason=${reason} preview_frame_id=${
        frameId ?? "-"
      } latest_frame_age_ms=${latestFrameAgeMs ?? "-"} source_age_at_sender_ms=${
        sourceAgeAtSenderMs ?? "-"
      } source_ts_ms=${sourceTimestampMs ?? "-"} source_ts_label=${
        sourceTimestampLabel ?? "-"
      } require_fresh_frames=${this.requireFreshFrames ? "yes" : "no"}`,
    );
    console.warn(
      `[sender-preview-freshness] JETSON PREVIEW STALL hard_stop reason=${reason} preview_frame_id=${
        frameId ?? "-"
      }`,
    );
    return true;
  }

  maybeRejectRepeatedPreviewFrame(framePayload, previewFramePair, frameId, source) {
    if (!this.requireFreshFrames) {
      return false;
    }

    const imageSignature = computePreviewPairSignature(previewFramePair);
    const previousSignature = this.previewFreshness.lastImageSignature;
    if (previousSignature !== imageSignature) {
      return false;
    }

    const nextRepeatCount = (this.previewFreshness.repeatCount ?? 0) + 1;
    if (nextRepeatCount < JETSON_PREVIEW_REQUIRED_FRESH_REPEAT_LIMIT) {
      return false;
    }

    const { sourceTimestampMs, sourceTimestampLabel, sourceAgeAtSenderMs } =
      this.resolvePreviewPayloadSourceTiming(framePayload);
    this.previewFreshness.repeatCount = nextRepeatCount;
    this.previewFreshness.hardStopActive = true;
    this.previewFreshness.lastHardStopReason = "repeat_window";
    this.dropRejectedPreviewFrame(frameId);
    console.warn(
      `[sender-preview-freshness] JETSON PREVIEW REPEAT hard_reject preview_frame_id=${
        frameId ?? "-"
      } image_sig=${imageSignature} repeat_count=${nextRepeatCount} repeat_limit=${JETSON_PREVIEW_REQUIRED_FRESH_REPEAT_LIMIT} source_ts_ms=${
        sourceTimestampMs ?? "-"
      } source_ts_label=${sourceTimestampLabel ?? "-"} source_age_at_sender_ms=${
        sourceAgeAtSenderMs ?? "-"
      } source=${source}`,
    );
    console.warn(
      `[sender-preview-freshness] JETSON PREVIEW STALL hard_stop reason=repeat_window preview_frame_id=${
        frameId ?? "-"
      }`,
    );
    return true;
  }

  noteAcceptedFreshPreviewFrame(framePayload, previewFramePair, frameId, source) {
    const {
      sourceTimestampMs,
      sourceTimestampLabel,
      sourceAgeAtSenderMs,
      senderReceivedAtMs,
    } = this.resolvePreviewPayloadSourceTiming(framePayload);
    const imageSignature = computePreviewPairSignature(previewFramePair);
    const previousSignature = this.previewFreshness.lastImageSignature;
    const previousSourceTimestampMs = this.previewFreshness.lastSourceTimestampMs;
    const signatureRepeated = previousSignature === imageSignature;
    const sourceTimestampAdvanced =
      typeof sourceTimestampMs === "number" &&
      typeof previousSourceTimestampMs === "number"
        ? sourceTimestampMs > previousSourceTimestampMs
        : undefined;
    const nowMs = this.nowFn();

    if (signatureRepeated) {
      this.previewFreshness.repeatCount += 1;
      if (
        this.previewFreshness.lastRepeatLogAtMs === undefined ||
        nowMs - this.previewFreshness.lastRepeatLogAtMs >=
          JETSON_PREVIEW_FRESHNESS_LOG_INTERVAL_MS
      ) {
        this.previewFreshness.lastRepeatLogAtMs = nowMs;
        console.warn(
          `[sender-preview-freshness] JETSON PREVIEW REPEAT detected preview_frame_id=${
            frameId ?? "-"
          } previous_preview_frame_id=${
            this.previewFreshness.lastPreviewFrameId ?? "-"
          } image_sig=${imageSignature} repeat_count=${
            this.previewFreshness.repeatCount
          } source_ts_ms=${sourceTimestampMs ?? "-"} source_ts_advanced=${
            sourceTimestampAdvanced === undefined
              ? "-"
              : sourceTimestampAdvanced
                ? "yes"
                : "no"
          } source_age_at_sender_ms=${sourceAgeAtSenderMs ?? "-"} source=${source}`,
        );
      }
    } else {
      this.previewFreshness.repeatCount = 0;
      if (
        this.previewFreshness.lastAdvanceLogAtMs === undefined ||
        nowMs - this.previewFreshness.lastAdvanceLogAtMs >=
          JETSON_PREVIEW_FRESHNESS_LOG_INTERVAL_MS
      ) {
        this.previewFreshness.lastAdvanceLogAtMs = nowMs;
        console.log(
          `[sender-preview-freshness] JETSON PREVIEW ADVANCE preview_frame_id=${
            frameId ?? "-"
          } image_sig=${imageSignature} source_ts_ms=${
            sourceTimestampMs ?? "-"
          } source_ts_label=${sourceTimestampLabel ?? "-"} source_age_at_sender_ms=${
            sourceAgeAtSenderMs ?? "-"
          } sender_received_at_ms=${senderReceivedAtMs ?? "-"} source=${source}`,
        );
      }
    }

    if (this.previewFreshness.hardStopActive) {
      console.log(
        `[sender-preview-freshness] JETSON PREVIEW RECOVERY resumed preview_frame_id=${
          frameId ?? "-"
        } reason=${this.previewFreshness.lastHardStopReason ?? "-"} source_age_at_sender_ms=${
          sourceAgeAtSenderMs ?? "-"
        }`,
      );
      this.previewFreshness.hardStopActive = false;
      this.previewFreshness.lastHardStopReason = undefined;
    }
    if (this.previewFreshness.awaitingPostControlFreshStart) {
      console.log(
        `[sender-preview-freshness] JETSON POST-CONTROL FRESH START preview_frame_id=${
          frameId ?? "-"
        } source_age_at_sender_ms=${sourceAgeAtSenderMs ?? "-"} image_sig=${imageSignature}`,
      );
      this.previewFreshness.awaitingPostControlFreshStart = false;
    }

    this.previewFreshness.lastImageSignature = imageSignature;
    this.previewFreshness.lastPreviewFrameId = frameId;
    this.previewFreshness.lastSourceTimestampMs = sourceTimestampMs;
  }

  consumeLatestPreviewFramePair() {
    if (
      this.previewPublisher.latestFramePayload === undefined ||
      this.previewPublisher.latestFrameId <= this.previewPublisher.lastConsumedFrameId
    ) {
      return undefined;
    }

    if (
      this.maybeExpirePreviewFramePayload(
        this.previewPublisher.latestFramePayload,
        this.previewPublisher.latestFrameId,
      )
    ) {
      return undefined;
    }

    let previewFramePair;
    try {
      previewFramePair = createPreviewFramePairFromPayload(
        this.previewPublisher.latestFramePayload,
        {
          sharedMemoryTransport: this.previewPublisher.sharedMemoryTransport,
        },
      );
    } catch (error) {
      if (this.handleRecoverablePreviewFrameReadError(error)) {
        return undefined;
      }
      throw error;
    }
    if (
      this.maybeRejectRepeatedPreviewFrame(
        this.previewPublisher.latestFramePayload,
        previewFramePair,
        this.previewPublisher.latestFrameId,
        "latest",
      )
    ) {
      return undefined;
    }
    this.previewPublisher.lastConsumedFrameId = this.previewPublisher.latestFrameId;
    this.noteAcceptedFreshPreviewFrame(
      this.previewPublisher.latestFramePayload,
      previewFramePair,
      this.previewPublisher.latestFrameId,
      "latest",
    );
    this.previewBridgeProbe?.recordConsumedFrame({
      frameId: this.previewPublisher.latestFrameId,
      consumedAtMs: this.nowFn(),
      source: "latest",
    });
    return previewFramePair;
  }

  async waitForNextPreviewFramePair() {
    const immediateFrame = this.consumeLatestPreviewFramePair();
    if (immediateFrame) {
      return immediateFrame;
    }

    if (!this.recordingState.active && !this.previewPublisher.child) {
      await this.startPreviewPublisher({
        reason: "capture_request",
      });
      const postStartFrame = this.consumeLatestPreviewFramePair();
      if (postStartFrame) {
        return postStartFrame;
      }
    }

    return new Promise((resolve, reject) => {
      const stallTimer = setTimeout(() => {
        if (this.recordingState.active) {
          this.previewPublisher.state = "unavailable";
          this.previewPublisher.statusText =
            "Jetson preview unavailable while stereo recording is active.";
          this.captureHealthState = "idle";
        } else {
          this.previewPublisher.state = "degraded";
          this.previewPublisher.statusText =
            "Jetson preview publisher is waiting for a fresh synchronized frame pair.";
          this.captureHealthState = "retrying";
        }
        this.updateStatus({
          state: "running",
          detailText: buildBridgePreviewLifecycleText(
            this,
            this.previewPublisher.statusText,
          ),
          lastError: undefined,
          captureHealthState: this.captureHealthState,
        });
      }, resolvePreviewWaitTimeoutMs(this));

      const waiter = {
        resolve: (framePayload, frameId) => {
          if (this.maybeExpirePreviewFramePayload(framePayload, frameId)) {
            if (this.isRunning && !this.recordingState.active) {
              this.previewPublisher.pendingFrameWaiters.push(waiter);
              return;
            }
            clearTimeout(stallTimer);
            reject(new Error("Jetson preview frame expired before consumption."));
            return;
          }
          try {
            const previewFramePair = createPreviewFramePairFromPayload(framePayload, {
              sharedMemoryTransport: this.previewPublisher.sharedMemoryTransport,
            });
            if (
              this.maybeRejectRepeatedPreviewFrame(
                framePayload,
                previewFramePair,
                typeof frameId === "number" && Number.isFinite(frameId)
                  ? frameId
                  : undefined,
                "waiter",
              )
            ) {
              if (this.isRunning && !this.recordingState.active) {
                this.previewPublisher.pendingFrameWaiters.push(waiter);
                return;
              }
              clearTimeout(stallTimer);
              reject(
                new Error(
                  "Jetson preview frame rejected because fresh-frame mode detected stale repeated imagery.",
                ),
              );
              return;
            }
            if (typeof frameId === "number" && Number.isFinite(frameId)) {
              this.previewPublisher.lastConsumedFrameId = frameId;
            }
            clearTimeout(stallTimer);
            this.noteAcceptedFreshPreviewFrame(
              framePayload,
              previewFramePair,
              typeof frameId === "number" && Number.isFinite(frameId)
                ? frameId
                : undefined,
              "waiter",
            );
            this.previewBridgeProbe?.recordConsumedFrame({
              frameId:
                typeof framePayload?.frame_id === "number" &&
                Number.isFinite(framePayload.frame_id)
                  ? Math.max(0, Math.round(framePayload.frame_id))
                  : undefined,
              consumedAtMs: this.nowFn(),
              source: "waiter",
            });
            resolve(previewFramePair);
          } catch (error) {
            if (
              this.handleRecoverablePreviewFrameReadError(error) &&
              this.isRunning &&
              !this.recordingState.active
            ) {
              this.previewPublisher.pendingFrameWaiters.push(waiter);
              return;
            }
            clearTimeout(stallTimer);
            reject(error);
          }
        },
        reject: (error) => {
          clearTimeout(stallTimer);
          reject(error);
        },
      };
      this.previewPublisher.pendingFrameWaiters.push(waiter);
    });
  }

  handlePreviewPublisherStdoutChunk(chunk) {
    let events;
    try {
      events = this.previewPublisher.streamParser.pushChunk(chunk);
    } catch (error) {
      const diagnostics = buildPreviewPublisherStartupDiagnostics(this);
      const message =
        error instanceof Error
          ? `Jetson preview publisher stream parse failed. ${error.message} ${diagnostics}`
          : `Jetson preview publisher stream parse failed. ${String(error)} ${diagnostics}`;
      console.error(`[sender-preview-startup] stdout parse failure: ${diagnostics}`);
      this.lastError = message;
      this.captureHealthState = "terminal_failure";
      this.lastTerminalFailureTime = this.nowFn();
      this.updateStatus({
        state: "running",
        detailText: message,
        lastError: message,
        captureHealthState: this.captureHealthState,
      });
      this.previewPublisher.rejectStartup?.(new Error(message));
      this.rejectPendingPreviewFrameWaiters(new Error(message));
      try {
        this.previewPublisher.child?.kill("SIGINT");
      } catch {}
      return;
    }

    for (const event of events) {
      this.handlePreviewPublisherEvent(event);
    }
  }

  handlePreviewPublisherEvent(payload) {
    const event = ensureObjectPayload(payload, "preview publisher event");
    this.recordPreviewPublisherParsedEvent(event);
    if (!this.previewPublisher.startupReady) {
      this.previewPublisher.startupReady = true;
      this.previewPublisher.resolveStartup?.(event);
      this.previewPublisher.resolveStartup = undefined;
      this.previewPublisher.rejectStartup = undefined;
    }

    if (event.event_type === "preview_status") {
      this.previewPublisher.captureTransport =
        typeof event.capture_transport === "string" && event.capture_transport.length > 0
          ? event.capture_transport
          : this.previewPublisher.captureTransport;
      this.previewPublisher.fallbackActive =
        typeof event.fallback_active === "boolean"
          ? event.fallback_active
          : this.previewPublisher.fallbackActive;
      this.previewPublisher.liveSourceKind =
        typeof event.live_source_kind === "string" && event.live_source_kind.length > 0
          ? event.live_source_kind
          : this.previewPublisher.liveSourceKind;
      this.previewPublisher.previewOutputWidth =
        typeof event.preview_output_width === "number" &&
        Number.isFinite(event.preview_output_width)
          ? Math.max(0, Math.round(event.preview_output_width))
          : this.previewPublisher.previewOutputWidth;
      this.previewPublisher.previewOutputHeight =
        typeof event.preview_output_height === "number" &&
        Number.isFinite(event.preview_output_height)
          ? Math.max(0, Math.round(event.preview_output_height))
          : this.previewPublisher.previewOutputHeight;
      this.previewPublisher.previewJpegQuality =
        typeof event.preview_jpeg_quality === "number" &&
        Number.isFinite(event.preview_jpeg_quality)
          ? Math.max(0, Math.round(event.preview_jpeg_quality))
          : this.previewPublisher.previewJpegQuality;
      this.previewPublisher.lowLatencyMode =
        typeof event.low_latency_mode === "boolean"
          ? event.low_latency_mode
          : this.previewPublisher.lowLatencyMode;
      this.previewPublisher.singleEyeMode =
        typeof event.single_eye_mode === "string" && event.single_eye_mode.length > 0
          ? event.single_eye_mode
          : this.previewPublisher.singleEyeMode;
      this.previewPublisher.state =
        typeof event.preview_state === "string" ? event.preview_state : "starting";
      this.previewPublisher.statusText =
        typeof event.status_text === "string" && event.status_text.length > 0
          ? event.status_text
          : "Jetson preview publisher status updated.";
      this.captureHealthState =
        this.previewPublisher.state === "degraded"
          ? "retrying"
          : this.recordingState.active
            ? "idle"
            : this.captureHealthState;
      this.updateStatus({
        state: "running",
        detailText: buildBridgePreviewLifecycleText(
          this,
          this.previewPublisher.statusText,
        ),
        lastError: undefined,
        captureHealthState: this.captureHealthState,
      });
      return;
    }

    if (event.event_type === "preview_frame") {
      const senderReceivedAtMs = this.nowFn();
      const eventWithSenderTiming = {
        ...event,
        sender_received_at_ms: senderReceivedAtMs,
      };
      this.previewPublisher.captureTransport =
        typeof event.capture_transport === "string" && event.capture_transport.length > 0
          ? event.capture_transport
          : this.previewPublisher.captureTransport;
      this.previewPublisher.fallbackActive =
        typeof event.fallback_active === "boolean"
          ? event.fallback_active
          : this.previewPublisher.fallbackActive;
      this.previewPublisher.liveSourceKind =
        typeof event.live_source_kind === "string" && event.live_source_kind.length > 0
          ? event.live_source_kind
          : this.previewPublisher.liveSourceKind;
      const {
        sourceTimestampMs,
        sourceTimestampLabel,
        sourceAgeAtSenderMs,
      } = this.resolvePreviewPayloadSourceTiming(eventWithSenderTiming);
      const frameId =
        typeof eventWithSenderTiming.frame_id === "number" &&
        Number.isFinite(eventWithSenderTiming.frame_id)
          ? Math.max(0, Math.round(eventWithSenderTiming.frame_id))
          : this.previewPublisher.latestFrameId + 1;
      const previousAvailableFrameId = this.previewPublisher.lastAvailableFrameId;
      const frameIdDeltaFromPrevious =
        typeof previousAvailableFrameId === "number" &&
        Number.isFinite(previousAvailableFrameId)
          ? frameId - previousAvailableFrameId
          : undefined;
      const frameIdGapFromPrevious =
        typeof frameIdDeltaFromPrevious === "number" &&
        Number.isFinite(frameIdDeltaFromPrevious)
          ? Math.max(0, frameIdDeltaFromPrevious - 1)
          : undefined;
      const availabilityIntervalMs =
        typeof this.previewPublisher.lastAvailableAtMs === "number" &&
        Number.isFinite(this.previewPublisher.lastAvailableAtMs)
          ? senderReceivedAtMs - this.previewPublisher.lastAvailableAtMs
          : undefined;
      const availabilityFpsObserved = updateObservedFpsEstimate({
        previousEstimate: this.previewPublisher.availabilityFpsObserved,
        intervalMs: availabilityIntervalMs,
      });
      const freshnessPolicy = this.resolvePreviewFreshnessPolicy();
      const hasPendingWaiters = this.previewPublisher.pendingFrameWaiters.length > 0;
      const overwroteUnconsumedLatest =
        !hasPendingWaiters &&
        this.previewPublisher.latestFrameId > this.previewPublisher.lastConsumedFrameId;
      const supersededFrameId = overwroteUnconsumedLatest
        ? this.previewPublisher.latestFrameId
        : undefined;
      this.previewPublisher.lastAvailableFrameId = frameId;
      this.previewPublisher.lastAvailableAtMs = senderReceivedAtMs;
      this.previewPublisher.latestSourceTimestampMs = sourceTimestampMs;
      this.previewPublisher.latestSourceTimestampLabel = sourceTimestampLabel;
      this.previewPublisher.latestSourceAgeAtSenderMs = sourceAgeAtSenderMs;
      this.previewPublisher.availabilityFpsObserved = availabilityFpsObserved;
      if (
        typeof sourceAgeAtSenderMs === "number" &&
        sourceAgeAtSenderMs >= freshnessPolicy.maxSourceAgeMs
      ) {
        console.warn(
          `[sender-preview-freshness] JETSON LIVE SOURCE STALE suspected preview_frame_id=${frameId} source_age_at_sender_ms=${sourceAgeAtSenderMs} source_ts_ms=${
            sourceTimestampMs ?? "-"
          } source_ts_label=${sourceTimestampLabel ?? "-"} capture_transport=${
            this.previewPublisher.captureTransport ?? "-"
          } require_fresh_frames=${this.requireFreshFrames ? "yes" : "no"} threshold_ms=${
            freshnessPolicy.maxSourceAgeMs
          }`,
        );
      } else if (
        this.previewFreshness.lastAdvanceLogAtMs === undefined ||
        senderReceivedAtMs - this.previewFreshness.lastAdvanceLogAtMs >=
          JETSON_PREVIEW_FRESHNESS_LOG_INTERVAL_MS
      ) {
        console.log(
          `[sender-preview-freshness] JETSON SOURCE TO SENDER preview_frame_id=${frameId} source_ts_ms=${
            sourceTimestampMs ?? "-"
          } source_ts_label=${sourceTimestampLabel ?? "-"} source_age_at_sender_ms=${
            sourceAgeAtSenderMs ?? "-"
          } sender_received_at_ms=${senderReceivedAtMs}`,
        );
      }
      if (overwroteUnconsumedLatest) {
        this.previewPublisher.supersededFrameDropCount += 1;
        const lastDropLogAtMs = this.previewPublisher.lastSupersededDropLogAtMs;
        if (
          typeof lastDropLogAtMs !== "number" ||
          senderReceivedAtMs - lastDropLogAtMs >= JETSON_PREVIEW_DROP_LOG_INTERVAL_MS
        ) {
          this.previewPublisher.lastSupersededDropLogAtMs = senderReceivedAtMs;
          console.log(
            `[sender-preview-latency] JETSON FRAME DROP superseded_before_encode dropped_preview_frame_id=${
              supersededFrameId ?? "-"
            } latest_preview_frame_id=${frameId} pending_waiters=${
              this.previewPublisher.pendingFrameWaiters.length
            } total_drops=${this.previewPublisher.supersededFrameDropCount}`,
          );
        }
      }
      this.previewPublisher.latestFramePayload = {
        ...eventWithSenderTiming,
        frame_id_delta_from_previous: frameIdDeltaFromPrevious,
        frame_id_gap_from_previous: frameIdGapFromPrevious,
        availability_fps_observed: availabilityFpsObserved,
      };
      this.previewPublisher.latestFrameId = frameId;
      this.previewPublisher.state = "live";
      this.previewPublisher.statusText = buildBridgePreviewFrameText(
        this.previewPublisher.latestFramePayload,
      );
      this.updateStatus({
        state: "running",
        detailText: buildBridgePreviewLifecycleText(
          this,
          this.previewPublisher.statusText,
        ),
        lastError: undefined,
        captureHealthState: "healthy",
      });
      this.previewBridgeProbe?.recordAvailableFrame({
        frameId,
        availableAtMs: senderReceivedAtMs,
        hasPendingWaiters,
        overwroteUnconsumedLatest,
      });
      this.resolvePendingPreviewFrameWaiters(
        this.previewPublisher.latestFramePayload,
        frameId,
      );
    }
  }

  recordPreviewPublisherStdoutChunk(chunk) {
    const normalizedChunk = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    if (normalizedChunk.byteLength === 0) {
      return;
    }

    this.previewPublisher.startupStdoutBytesReceived =
      (this.previewPublisher.startupStdoutBytesReceived ?? 0) + normalizedChunk.byteLength;
    if (this.previewPublisher.startupFirstStdoutAtMs !== undefined) {
      return;
    }

    const elapsedMs = resolvePreviewPublisherStartupElapsedMs(this);
    const headerText = describePreviewPublisherStartupHeader(normalizedChunk);
    this.previewPublisher.startupFirstStdoutAtMs = elapsedMs;
    this.previewPublisher.startupFirstStdoutByteLength = normalizedChunk.byteLength;
    this.previewPublisher.startupFirstStdoutHeaderText = headerText;
    console.log(
      `[sender-preview-startup] first stdout chunk after ${formatPreviewPublisherStartupElapsedMs(
        elapsedMs,
      )}: reason=${this.previewPublisher.startupReason ?? "-"} pid=${
        this.previewPublisher.child?.pid ?? "?"
      } bytes=${normalizedChunk.byteLength} ${headerText}`,
    );
  }

  recordPreviewPublisherStderrChunk(chunk) {
    const normalizedChunk = typeof chunk === "string" ? chunk : String(chunk ?? "");
    if (normalizedChunk.length === 0) {
      return;
    }

    this.previewPublisher.startupStderrBytesReceived =
      (this.previewPublisher.startupStderrBytesReceived ?? 0) +
      Buffer.byteLength(normalizedChunk, "utf8");
    if (this.previewPublisher.startupFirstStderrAtMs !== undefined) {
      return;
    }

    const elapsedMs = resolvePreviewPublisherStartupElapsedMs(this);
    this.previewPublisher.startupFirstStderrAtMs = elapsedMs;
    console.log(
      `[sender-preview-startup] first stderr chunk after ${formatPreviewPublisherStartupElapsedMs(
        elapsedMs,
      )}: reason=${this.previewPublisher.startupReason ?? "-"} pid=${
        this.previewPublisher.child?.pid ?? "?"
      } preview="${truncatePreviewPublisherStartupText(normalizedChunk)}"`,
    );
  }

  relayPreviewPublisherDiagnosticStderr(chunk) {
    const normalizedChunk = typeof chunk === "string" ? chunk : String(chunk ?? "");
    if (normalizedChunk.length === 0) {
      return;
    }

    const bufferedChunk = `${this.previewPublisher.stderrRelayCarryover ?? ""}${normalizedChunk}`;
    const lines = bufferedChunk.split(/\r?\n/);
    this.previewPublisher.stderrRelayCarryover = lines.pop() ?? "";

    for (const line of lines) {
      const sanitizedLine = sanitizeText(line);
      if (!sanitizedLine.includes("JETSON ")) {
        continue;
      }
      console.log(`[sender-preview-control] ${sanitizedLine}`);
    }
  }

  recordPreviewPublisherParsedEvent(event) {
    if (this.previewPublisher.startupFirstParsedEventAtMs !== undefined) {
      return;
    }

    const elapsedMs = resolvePreviewPublisherStartupElapsedMs(this);
    const eventType =
      typeof event.event_type === "string" && event.event_type.length > 0
        ? event.event_type
        : "unknown";
    const previewState =
      typeof event.preview_state === "string" && event.preview_state.length > 0
        ? event.preview_state
        : undefined;
    const statusText =
      typeof event.status_text === "string" && event.status_text.length > 0
        ? event.status_text
        : undefined;
    this.previewPublisher.startupFirstParsedEventAtMs = elapsedMs;
    this.previewPublisher.startupFirstParsedEventType = eventType;
    this.previewPublisher.startupFirstParsedPreviewState = previewState;
    this.previewPublisher.startupFirstParsedStatusText = statusText;
    console.log(
      `[sender-preview-startup] startup ready after ${formatPreviewPublisherStartupElapsedMs(
        elapsedMs,
      )}: reason=${this.previewPublisher.startupReason ?? "-"} pid=${
        this.previewPublisher.child?.pid ?? "?"
      } event_type=${eventType} preview_state=${previewState ?? "-"} status="${
        statusText ?? "-"
      }"`,
    );
  }

  async handlePreviewPublisherUnexpectedExit(error) {
    const message = error instanceof Error ? error.message : String(error);
    this.previewPublisher.rejectStartup?.(error);
    this.previewPublisher.resolveStartup = undefined;
    this.previewPublisher.rejectStartup = undefined;
    this.previewPublisher.startupReady = false;
    this.previewPublisher.child = undefined;
    this.previewPublisher.exitPromise = undefined;
    this.previewPublisher.state = "stopped";
    this.previewPublisher.statusText = `Jetson preview publisher failed to start. ${message}`;
    this.lastError = this.previewPublisher.statusText;
    this.captureHealthState = "terminal_failure";
    this.lastTerminalFailureTime = this.nowFn();
    this.updateStatus({
      state: "running",
      detailText: buildBridgePreviewLifecycleText(
        this,
        this.previewPublisher.statusText,
      ),
      lastError: this.lastError,
      captureHealthState: this.captureHealthState,
    });
    this.rejectPendingPreviewFrameWaiters(new Error(this.previewPublisher.statusText));
  }

  async handlePreviewPublisherProcessExit(code, signal) {
    const intentionalStopReason = this.previewPublisher.intentionalStopReason;
    const stoppedIntentionally =
      typeof intentionalStopReason === "string" && intentionalStopReason.length > 0;
    const statusText = stoppedIntentionally
      ? resolvePreviewPublisherStopText(this, intentionalStopReason)
      : buildPreviewPublisherExitText(code, signal, this.previewPublisher.stderrBuffer);

    if (!this.previewPublisher.startupReady && !stoppedIntentionally) {
      this.previewPublisher.rejectStartup?.(new Error(statusText));
    }
    this.previewPublisher.resolveStartup = undefined;
    this.previewPublisher.rejectStartup = undefined;
    this.previewPublisher.startupReady = false;
    this.previewPublisher.child = undefined;
    this.previewPublisher.exitPromise = undefined;
    this.previewPublisher.stderrBuffer = "";
    this.previewPublisher.stderrRelayCarryover = "";
    this.previewPublisher.streamParser = new JetsonPreviewPublisherStreamParser();
    this.previewPublisher.intentionalStopReason = undefined;
    this.previewPublisher.latestFramePayload = undefined;
    this.previewPublisher.latestFrameId = 0;
    this.previewPublisher.lastConsumedFrameId = 0;
    this.previewPublisher.state = stoppedIntentionally
      ? resolvePreviewPublisherLifecycleState(intentionalStopReason)
      : "stopped";
    this.previewPublisher.statusText = statusText;

    if (stoppedIntentionally) {
      this.updateStatus({
        state: "running",
        detailText: buildBridgePreviewLifecycleText(this, statusText),
        lastError:
          intentionalStopReason === "recording_active" ? undefined : this.status.lastError,
        captureHealthState:
          intentionalStopReason === "recording_active" ? "idle" : this.captureHealthState,
      });
      return;
    }

    this.lastError = statusText;
    this.captureHealthState = "terminal_failure";
    this.lastTerminalFailureTime = this.nowFn();
    this.updateStatus({
      state: "running",
      detailText: buildBridgePreviewLifecycleText(this, statusText),
      lastError: statusText,
      captureHealthState: this.captureHealthState,
    });
    this.rejectPendingPreviewFrameWaiters(new Error(statusText));
  }

  resolvePendingPreviewFrameWaiters(framePayload, frameId) {
    const waiters = this.previewPublisher.pendingFrameWaiters.splice(0);
    for (const waiter of waiters) {
      try {
        waiter.resolve(framePayload, frameId);
      } catch (error) {
        waiter.reject(error);
      }
    }
  }

  rejectPendingPreviewFrameWaiters(error) {
    const waiters = this.previewPublisher.pendingFrameWaiters.splice(0);
    for (const waiter of waiters) {
      waiter.reject(error);
    }
  }

  buildProfileArgs() {
    return typeof this.options.jetsonRuntimeProfile === "string" &&
      this.options.jetsonRuntimeProfile.trim().length > 0
      ? ["--profile", this.options.jetsonRuntimeProfile.trim()]
      : [];
  }

  buildConfigArgs() {
    return ["--config", this.options.jetsonRuntimeConfigPath];
  }

  async executeJsonCommand(args, options) {
    const taskPromise = this.commandQueue.then(async () => {
      const result = await executeCommandWithCapturedOutput({
        execFileImpl: this.execFileImpl,
        command: this.options.jetsonRuntimePythonBin,
        args: [this.options.jetsonRuntimeAppPath, ...this.buildConfigArgs(), ...args],
        cwd: this.options.jetsonRuntimeWorkingDirectory,
        maxBuffer: this.commandMaxBufferBytes,
      });
      const payload = tryParseJsonPayload(result.stdout);
      if (!result.ok && !(options.allowNonZeroWithJson && payload)) {
        throw new Error(
          createCommandFailureMessage(
            options.description,
            result.exitCode,
            sanitizeText(result.stderr || result.stdout),
          ),
        );
      }
      if (!payload) {
        throw new Error(
          `${options.description} did not return valid JSON output from jetson_runtime/app.py.`,
        );
      }
      return {
        ...result,
        payload,
      };
    });
    this.commandQueue = taskPromise.catch(() => {});
    return taskPromise;
  }

  recordCaptureFailure(options) {
    const message =
      options.error instanceof Error ? options.error.message : String(options.error);
    this.failedCaptures += 1;
    this.consecutiveFailureCount += 1;
    this.transientFailureCount += 1;
    this.lastCaptureDurationMs = options.captureDurationMs;
    this.lastTerminalFailureTime = this.nowFn();
    this.captureHealthState = "terminal_failure";
    this.lastError = message;
    this.recentCaptureEvents = appendRecentCaptureEvent(this.recentCaptureEvents, {
      timestampMs: this.nowFn(),
      eventType: "terminal_failure",
      summary: `${options.summaryPrefix}: ${message}`,
    });
    this.updateStatus({
      state: "running",
      detailText: `${options.summaryPrefix}: ${message}`,
      lastError: message,
      captureHealthState: this.captureHealthState,
    });
  }

  recordCaptureSuccess(options) {
    const nowMs = this.nowFn();
    const recoveredFromFailure = this.consecutiveFailureCount > 0;
    const previousSuccessfulCaptureTimestampMs = this.lastSuccessfulCaptureTimestampMs;
    this.successfulCaptures += 1;
    this.consecutiveFailureCount = 0;
    this.lastCaptureTimestampMs = nowMs;
    this.lastSuccessfulCaptureTimestampMs = nowMs;
    this.lastCaptureDurationMs = options.captureDurationMs;
    this.effectiveFrameIntervalMs =
      typeof previousSuccessfulCaptureTimestampMs === "number"
        ? Math.max(0, nowMs - previousSuccessfulCaptureTimestampMs)
        : this.effectiveFrameIntervalMs;
    this.totalSuccessfulCaptureDurationMs += options.captureDurationMs;
    this.averageCaptureDurationMs =
      this.successfulCaptures > 0
        ? this.totalSuccessfulCaptureDurationMs / this.successfulCaptures
        : options.captureDurationMs;
    this.captureHealthState = recoveredFromFailure ? "recovered" : "healthy";
    this.lastRecoveryTime = recoveredFromFailure ? nowMs : this.lastRecoveryTime;
    this.recoveryCount = recoveredFromFailure
      ? this.recoveryCount + 1
      : this.recoveryCount;
    this.lastError = undefined;
    if (options.artifactSummary !== undefined) {
      this.lastArtifactSummary = options.artifactSummary;
    }

    if (recoveredFromFailure && options.recoverySummary) {
      this.recentCaptureEvents = appendRecentCaptureEvent(this.recentCaptureEvents, {
        timestampMs: nowMs,
        eventType: "recovered",
        summary: options.recoverySummary,
      });
    }
  }
}

function normalizeJetsonRuntimeOptions(options) {
  const appPath =
    typeof options.jetsonRuntimeAppPath === "string" &&
    options.jetsonRuntimeAppPath.trim().length > 0
      ? path.resolve(options.jetsonRuntimeAppPath)
      : DEFAULT_JETSON_RUNTIME_APP_PATH;
  const configPath =
    typeof options.jetsonRuntimeConfigPath === "string" &&
    options.jetsonRuntimeConfigPath.trim().length > 0
      ? path.resolve(options.jetsonRuntimeConfigPath)
      : DEFAULT_JETSON_RUNTIME_CONFIG_PATH;

  return {
    ...options,
    jetsonRuntimePythonBin:
      typeof options.jetsonRuntimePythonBin === "string" &&
      options.jetsonRuntimePythonBin.trim().length > 0
        ? options.jetsonRuntimePythonBin.trim()
        : DEFAULT_JETSON_RUNTIME_PYTHON_BIN,
    jetsonRuntimeAppPath: appPath,
    jetsonRuntimeConfigPath: configPath,
    jetsonRuntimeWorkingDirectory:
      typeof options.jetsonRuntimeWorkingDirectory === "string" &&
      options.jetsonRuntimeWorkingDirectory.trim().length > 0
        ? path.resolve(options.jetsonRuntimeWorkingDirectory)
        : path.dirname(appPath),
    jetsonRuntimeProfile:
      typeof options.jetsonRuntimeProfile === "string" &&
      options.jetsonRuntimeProfile.trim().length > 0
        ? options.jetsonRuntimeProfile.trim()
        : undefined,
    jetsonPreviewEnabled: Boolean(options.jetsonPreviewEnabled),
    jetsonRunPreflightOnStart:
      options.jetsonRunPreflightOnStart === undefined
        ? true
        : Boolean(options.jetsonRunPreflightOnStart),
  };
}

function resolvePreferredExistingPath(preferredPath, fallbackPath) {
  if (fs.existsSync(preferredPath)) {
    return path.resolve(preferredPath);
  }
  if (fs.existsSync(fallbackPath)) {
    return path.resolve(fallbackPath);
  }

  return path.resolve(preferredPath);
}

function resolveSensorLabel(sensorId, eyeLabel) {
  if (sensorId === undefined || sensorId === null || String(sensorId).length === 0) {
    return `${eyeLabel}:unknown`;
  }

  return `sensor:${String(sensorId)}`;
}

function ensureObjectPayload(payload, description) {
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new Error(`Expected ${description} to be a JSON object.`);
  }

  return payload;
}

function createPreviewFramePairFromPayload(previewPayload, options = {}) {
  const leftPayload = ensureObjectPayload(previewPayload.left, "preview left payload");
  const rightPayload = ensureObjectPayload(
    previewPayload.right,
    "preview right payload",
  );
  const timestampMs =
    typeof previewPayload.timestamp_ms === "number" &&
    Number.isFinite(previewPayload.timestamp_ms)
      ? previewPayload.timestamp_ms
      : Date.now();
  const publishedAtMs =
    typeof previewPayload.published_at_ms === "number" &&
    Number.isFinite(previewPayload.published_at_ms)
      ? previewPayload.published_at_ms
      : undefined;
  const frameEmitCompleteAtMs =
    typeof previewPayload.frame_emit_completed_at_ms === "number" &&
    Number.isFinite(previewPayload.frame_emit_completed_at_ms)
      ? previewPayload.frame_emit_completed_at_ms
      : publishedAtMs;
  const senderReceivedAtMs =
    typeof previewPayload.sender_received_at_ms === "number" &&
    Number.isFinite(previewPayload.sender_received_at_ms)
      ? previewPayload.sender_received_at_ms
      : undefined;
  const timingDebugEnabled = previewPayload.timing_debug_enabled === true;
  const previewReceivedMs =
    typeof previewPayload.preview_received_ms === "number" &&
    Number.isFinite(previewPayload.preview_received_ms)
      ? previewPayload.preview_received_ms
      : timestampMs;
  const capturePtsMs =
    typeof previewPayload.capture_pts_ms === "number" &&
    Number.isFinite(previewPayload.capture_pts_ms)
      ? previewPayload.capture_pts_ms
      : undefined;
  const captureTsMs =
    typeof previewPayload.capture_ts_ms === "number" &&
    Number.isFinite(previewPayload.capture_ts_ms)
      ? previewPayload.capture_ts_ms
      : capturePtsMs ?? timestampMs;
  const encodeStartTsMs =
    typeof previewPayload.encode_start_ts_ms === "number" &&
    Number.isFinite(previewPayload.encode_start_ts_ms)
      ? previewPayload.encode_start_ts_ms
      : undefined;
  const encodeEndTsMs =
    typeof previewPayload.encode_end_ts_ms === "number" &&
    Number.isFinite(previewPayload.encode_end_ts_ms)
      ? previewPayload.encode_end_ts_ms
      : undefined;
  const publishTsMs =
    typeof previewPayload.publish_ts_ms === "number" &&
    Number.isFinite(previewPayload.publish_ts_ms)
      ? previewPayload.publish_ts_ms
      : publishedAtMs;
  const capturePtsSource =
    typeof previewPayload.capture_pts_source === "string" &&
    previewPayload.capture_pts_source.length > 0
      ? previewPayload.capture_pts_source
      : undefined;
  const capturePtsAvailable =
    typeof previewPayload.capture_pts_available === "boolean"
      ? previewPayload.capture_pts_available
      : capturePtsMs !== undefined
        ? true
        : undefined;
  const hasTimingDebugPayload =
    timingDebugEnabled ||
    typeof previewPayload.preview_received_ms === "number" ||
    capturePtsMs !== undefined ||
    capturePtsSource !== undefined ||
    typeof capturePtsAvailable === "boolean";
  const timingDebugExtras = hasTimingDebugPayload
    ? {
        timingDebugEnabled,
        previewTimingDebugEnabled: timingDebugEnabled,
        previewReceivedMs,
        publishedAtMs,
        senderReceivedAtMs,
        ...(capturePtsMs !== undefined
          ? {
              capturePtsMs,
              previewCapturePtsMs: capturePtsMs,
            }
          : {}),
        ...(capturePtsSource !== undefined
          ? {
              capturePtsSource,
              previewCapturePtsSource: capturePtsSource,
            }
          : {}),
        ...(typeof capturePtsAvailable === "boolean"
          ? {
              capturePtsAvailable,
              previewCapturePtsAvailable: capturePtsAvailable,
            }
          : {}),
      }
    : {};
  const previewFrameId =
    typeof previewPayload.frame_id === "number" &&
    Number.isFinite(previewPayload.frame_id)
      ? previewPayload.frame_id
      : undefined;
  const previewFrameIdDelta =
    typeof previewPayload.frame_id_delta_from_previous === "number" &&
    Number.isFinite(previewPayload.frame_id_delta_from_previous)
      ? previewPayload.frame_id_delta_from_previous
      : undefined;
  const previewFrameGapFromPrevious =
    typeof previewPayload.frame_id_gap_from_previous === "number" &&
    Number.isFinite(previewPayload.frame_id_gap_from_previous)
      ? previewPayload.frame_id_gap_from_previous
      : undefined;
  const previewAvailabilityFpsObserved =
    typeof previewPayload.availability_fps_observed === "number" &&
    Number.isFinite(previewPayload.availability_fps_observed)
      ? previewPayload.availability_fps_observed
      : undefined;
  const profileName =
    typeof previewPayload.profile_name === "string" &&
    previewPayload.profile_name.length > 0
      ? previewPayload.profile_name
      : "unknown";
  const transportMode =
    typeof previewPayload.transport_mode === "string" &&
    previewPayload.transport_mode.length > 0
      ? previewPayload.transport_mode
      : "inline_bytes";
  const leftWidth = resolvePreviewEyeDimension(leftPayload.image_width);
  const leftHeight = resolvePreviewEyeDimension(leftPayload.image_height);
  const rightWidth = resolvePreviewEyeDimension(rightPayload.image_width);
  const rightHeight = resolvePreviewEyeDimension(rightPayload.image_height);
  const leftReceivedAtMs =
    typeof leftPayload.received_at_ms === "number" &&
    Number.isFinite(leftPayload.received_at_ms)
      ? leftPayload.received_at_ms
      : undefined;
  const rightReceivedAtMs =
    typeof rightPayload.received_at_ms === "number" &&
    Number.isFinite(rightPayload.received_at_ms)
      ? rightPayload.received_at_ms
      : undefined;
  const { leftBuffer, rightBuffer } = resolvePreviewFrameBuffers(
    previewPayload,
    transportMode,
    options.sharedMemoryTransport,
  );
  const leftFrame = createImageFrameFromBuffer({
    bytes: leftBuffer,
    mimeType:
      typeof leftPayload.mime_type === "string" && leftPayload.mime_type.length > 0
        ? leftPayload.mime_type
        : "image/jpeg",
    width: leftWidth,
    height: leftHeight,
    sourceLabel: `jetson-preview-left-${profileName}.jpg`,
    title: "Jetson Runtime Preview",
    backgroundHex: "#143958",
    accentHex: "#77d9ff",
    metadata: {
      captureBackend: "jetson",
      previewBridge: "jetson_runtime",
      previewTransport: transportMode,
      previewProfileName: profileName,
      previewCapturedAt:
        leftPayload.captured_at ?? leftPayload.received_at_ms ?? timestampMs,
      previewFileSizeBytes:
        leftPayload.file_size_bytes ?? leftPayload.byte_size ?? leftBuffer.byteLength,
      previewMetadataSource:
        leftPayload.metadata_source ?? "jetson_preview_publisher",
      previewEye: "left",
    },
  });
  const rightFrame = createImageFrameFromBuffer({
    bytes: rightBuffer,
    mimeType:
      typeof rightPayload.mime_type === "string" && rightPayload.mime_type.length > 0
        ? rightPayload.mime_type
        : "image/jpeg",
    width: rightWidth,
    height: rightHeight,
    sourceLabel: `jetson-preview-right-${profileName}.jpg`,
    title: "Jetson Runtime Preview",
    backgroundHex: "#4a2746",
    accentHex: "#f2c0ff",
    metadata: {
      captureBackend: "jetson",
      previewBridge: "jetson_runtime",
      previewTransport: transportMode,
      previewProfileName: profileName,
      previewCapturedAt:
        rightPayload.captured_at ?? rightPayload.received_at_ms ?? timestampMs,
      previewFileSizeBytes:
        rightPayload.file_size_bytes ??
        rightPayload.byte_size ??
        rightBuffer.byteLength,
      previewMetadataSource:
        rightPayload.metadata_source ?? "jetson_preview_publisher",
      previewEye: "right",
    },
  });

  return {
    timestampMs,
    timestamp: timestampMs,
    left: leftFrame,
    right: rightFrame,
    overlayLabel: `Jetson Preview ${new Date(timestampMs).toISOString()}`,
    tags: ["jetson", "runtime_preview", "preview_frame"],
    extras: {
      captureBackend: "jetson",
      previewBridgeMode: "jetson_runtime_preview_bridge",
      previewTransport: transportMode,
      previewMode: previewPayload.mode,
      previewFrameId,
      previewFrameIdDelta,
      previewFrameGapFromPrevious,
      previewPairTimestampMs: timestampMs,
      previewPublisherPublishedAtMs: publishedAtMs,
      previewFrameEmitCompleteAtMs: frameEmitCompleteAtMs,
      previewSenderReceivedAtMs: senderReceivedAtMs,
      captureTsMs,
      capture_ts_ms: captureTsMs,
      ...(encodeStartTsMs === undefined
        ? {}
        : {
            encodeStartTsMs,
            encode_start_ts_ms: encodeStartTsMs,
          }),
      ...(encodeEndTsMs === undefined
        ? {}
        : {
            encodeEndTsMs,
            encode_end_ts_ms: encodeEndTsMs,
          }),
      ...(publishTsMs === undefined
        ? {}
        : {
            publishTsMs,
            publish_ts_ms: publishTsMs,
          }),
      previewLeftReceivedAtMs: leftReceivedAtMs,
      previewRightReceivedAtMs: rightReceivedAtMs,
      previewProfileName: profileName,
      previewCaptureDurationMs: previewPayload.capture_duration_ms,
      previewPublishFps: previewPayload.publish_fps,
      previewAvailabilityFpsObserved,
      previewCaptureTransport: previewPayload.capture_transport,
      previewFallbackActive: previewPayload.fallback_active,
      previewLiveSourceKind: previewPayload.live_source_kind,
      previewOutputWidth: previewPayload.preview_output_width,
      previewOutputHeight: previewPayload.preview_output_height,
      previewJpegQuality: previewPayload.preview_jpeg_quality,
      previewLowLatencyMode: previewPayload.low_latency_mode,
      previewSingleEyeMode: previewPayload.single_eye_mode,
      ...timingDebugExtras,
    },
  };
}

function resolvePreviewEyeDimension(value) {
  return typeof value === "number" && Number.isFinite(value) && value > 0
    ? Math.round(value)
    : undefined;
}

function resolvePreviewFrameBuffers(
  previewPayload,
  transportMode,
  sharedMemoryTransport,
) {
  if (transportMode === "shared_memory") {
    if (!sharedMemoryTransport) {
      throw new Error(
        "Jetson preview frame announced shared-memory transport without an attached shared-memory bridge.",
      );
    }
    const sharedMemoryFrame = sharedMemoryTransport.readFramePair(previewPayload);
    return {
      leftBuffer: sharedMemoryFrame.leftBytes,
      rightBuffer: sharedMemoryFrame.rightBytes,
    };
  }

  return {
    leftBuffer: resolvePreviewEyeBytes(previewPayload.left, "left"),
    rightBuffer: resolvePreviewEyeBytes(previewPayload.right, "right"),
  };
}

function resolvePreviewEyeBytes(payload, eyeLabel) {
  if (Buffer.isBuffer(payload?.bytes)) {
    return payload.bytes;
  }
  if (payload?.bytes instanceof Uint8Array) {
    return Buffer.from(payload.bytes);
  }
  if (
    typeof payload?.base64_data === "string" &&
    payload.base64_data.trim().length > 0
  ) {
    return Buffer.from(payload.base64_data, "base64");
  }

  throw new Error(`Preview payload is missing ${eyeLabel} JPEG bytes.`);
}

async function executeCommandWithCapturedOutput(options) {
  return new Promise((resolve) => {
    options.execFileImpl(
      options.command,
      options.args,
      {
        cwd: options.cwd,
        encoding: "utf8",
        maxBuffer: options.maxBuffer,
      },
      (error, stdout, stderr) => {
        if (error) {
          resolve({
            ok: false,
            exitCode:
              typeof error.code === "number" ? error.code : error.errno ?? 1,
            stdout: stdout ?? "",
            stderr: stderr ?? "",
          });
          return;
        }

        resolve({
          ok: true,
          exitCode: 0,
          stdout: stdout ?? "",
          stderr: stderr ?? "",
        });
      },
    );
  });
}

function createCommandFailureMessage(description, exitCode, errorText) {
  const exitCodeText =
    exitCode === undefined || exitCode === null ? "unknown" : String(exitCode);
  const details = errorText && errorText.length > 0 ? ` ${errorText}` : "";
  return `${description} failed with exit code ${exitCodeText}.${details}`.trim();
}

function tryParseJsonPayload(value) {
  const trimmed = typeof value === "string" ? value.trim() : "";
  if (trimmed.length === 0) {
    return undefined;
  }

  try {
    return JSON.parse(trimmed);
  } catch {
    return undefined;
  }
}

function resolveEffectiveFrameIntervalMs(effectiveConfig, profileDescription) {
  const fps =
    profileDescription?.fps ??
    effectiveConfig?.camera?.fps ??
    effectiveConfig?.active_profile?.fps;
  if (typeof fps !== "number" || !Number.isFinite(fps) || fps <= 0) {
    return undefined;
  }

  return 1000 / fps;
}

function resolveHealthStateFromBridge(bridge) {
  if (bridge.lastError) {
    return "terminal_failure";
  }
  if (!bridge.lastPreflightReport) {
    return bridge.effectiveConfig ? "healthy" : "idle";
  }
  if (bridge.lastPreflightReport.ok) {
    return "healthy";
  }
  return "terminal_failure";
}

function buildBridgeStatusText(bridge) {
  const activeProfile =
    bridge.profileDescription ?? bridge.effectiveConfig?.active_profile;
  const inputWidth =
    activeProfile?.input_resolution?.width ?? bridge.effectiveConfig?.camera?.width;
  const inputHeight =
    activeProfile?.input_resolution?.height ?? bridge.effectiveConfig?.camera?.height;
  const outputWidth =
    activeProfile?.output_resolution?.width ??
    bridge.effectiveConfig?.camera?.output_width;
  const outputHeight =
    activeProfile?.output_resolution?.height ??
    bridge.effectiveConfig?.camera?.output_height;
  const fps = activeProfile?.fps ?? bridge.effectiveConfig?.camera?.fps;
  const outputMode = activeProfile?.output_mode ?? bridge.effectiveConfig?.output?.mode;
  const preflight =
    bridge.lastPreflightReport?.overall_status?.toUpperCase() ?? "PENDING";
  const recordingText = bridge.recordingState.active ? "active" : "idle";
  const previewText = bridge.options.jetsonPreviewEnabled
    ? `preview=${bridge.previewPublisher?.state ?? "unavailable"}`
    : "preview=disabled";

  return [
    bridge.options.jetsonPreviewEnabled
      ? "Jetson runtime preview bridge ready."
      : "Jetson runtime control bridge ready.",
    activeProfile?.name ? `profile=${activeProfile.name}` : undefined,
    inputWidth && inputHeight ? `input=${inputWidth}x${inputHeight}` : undefined,
    outputWidth && outputHeight ? `output=${outputWidth}x${outputHeight}` : undefined,
    typeof fps === "number" ? `fps=${fps}` : undefined,
    outputMode ? `output_mode=${outputMode}` : undefined,
    `preflight=${preflight}`,
    `recording=${recordingText}`,
    previewText,
  ]
    .filter((part) => typeof part === "string" && part.length > 0)
    .join(" ");
}

function buildBridgePreviewFrameText(previewPayload) {
  const profileName =
    typeof previewPayload.profile_name === "string" &&
    previewPayload.profile_name.length > 0
      ? previewPayload.profile_name
      : "unknown";
  const frameId =
    typeof previewPayload.frame_id === "number" &&
    Number.isFinite(previewPayload.frame_id)
      ? previewPayload.frame_id
      : undefined;

  return [
    "Jetson preview live.",
    `profile=${profileName}`,
    frameId !== undefined ? `frame_id=${frameId}` : undefined,
    typeof previewPayload.transport_mode === "string"
      ? `transport=${previewPayload.transport_mode}`
      : undefined,
    typeof previewPayload.publish_fps === "number"
      ? `publish_fps=${previewPayload.publish_fps}`
      : undefined,
  ]
    .filter((part) => typeof part === "string" && part.length > 0)
    .join(" ");
}

function buildBridgeArtifactText(actionLabel, artifactSummary) {
  const sizeText =
    typeof artifactSummary.file_size_bytes === "number"
      ? `${artifactSummary.file_size_bytes} bytes`
      : "size unavailable";

  return [
    `Jetson ${actionLabel} completed.`,
    artifactSummary.path ? `path=${artifactSummary.path}` : undefined,
    sizeText,
    artifactSummary.captured_at
      ? `captured_at=${artifactSummary.captured_at}`
      : undefined,
  ]
    .filter((part) => typeof part === "string" && part.length > 0)
    .join(" ");
}

function buildBridgeRecordingText(bridge, prefix) {
  const activeProfile =
    bridge.profileDescription ?? bridge.effectiveConfig?.active_profile;
  return [
    prefix,
    activeProfile?.name ? `profile=${activeProfile.name}` : undefined,
    bridge.recordingState.outputPath
      ? `output=${bridge.recordingState.outputPath}`
      : undefined,
  ]
    .filter((part) => typeof part === "string" && part.length > 0)
    .join(" ");
}

function sanitizeText(value) {
  return typeof value === "string" ? value.replace(/\s+/g, " ").trim() : "";
}

function truncatePreviewPublisherStartupText(value) {
  const sanitized = sanitizeText(value);
  if (sanitized.length <= PREVIEW_PUBLISHER_STARTUP_STDERR_PREVIEW_CHARS) {
    return sanitized;
  }
  return `${sanitized.slice(0, PREVIEW_PUBLISHER_STARTUP_STDERR_PREVIEW_CHARS - 3)}...`;
}

function formatPreviewPublisherStartupElapsedMs(value) {
  return typeof value === "number" && Number.isFinite(value)
    ? `${Math.max(0, Math.round(value))}ms`
    : "-";
}

function resolvePreviewPublisherStartupElapsedMs(bridge) {
  const startedAtMs = bridge.previewPublisher.startupStartedAtMs;
  if (
    typeof startedAtMs !== "number" ||
    !Number.isFinite(startedAtMs) ||
    startedAtMs <= 0
  ) {
    return undefined;
  }

  return Math.max(0, bridge.nowFn() - startedAtMs);
}

function describePreviewPublisherStartupHeader(chunk) {
  const normalizedChunk = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
  const headerPreviewHex = normalizedChunk
    .subarray(0, Math.min(normalizedChunk.byteLength, PREVIEW_PUBLISHER_STREAM_HEADER_PREVIEW_BYTES))
    .toString("hex");
  if (normalizedChunk.byteLength < PREVIEW_PUBLISHER_STREAM_HEADER_SIZE_BYTES) {
    return `header=partial bytes=${normalizedChunk.byteLength} hex=${headerPreviewHex || "-"}`;
  }

  const magic = normalizedChunk.subarray(0, 4).toString("ascii");
  const version = normalizedChunk[4];
  const messageType = normalizedChunk[5];
  const payloadLength = normalizedChunk.readUInt32BE(6);
  return [
    `header_magic=${sanitizeText(magic) || "-"}`,
    `header_version=${version}`,
    `header_type=${describePreviewPublisherStreamMessageType(messageType)}`,
    `header_payload_bytes=${payloadLength}`,
    `header_hex=${headerPreviewHex || "-"}`,
  ].join(" ");
}

function describePreviewPublisherStreamMessageType(messageType) {
  switch (messageType) {
    case 1:
      return "preview_status(1)";
    case 2:
      return "preview_frame(2)";
    case 3:
      return "preview_frame_shared_memory(3)";
    default:
      return `unknown(${messageType})`;
  }
}

function buildPreviewPublisherStartupDiagnostics(bridge) {
  const parserBufferBytes =
    bridge.previewPublisher?.streamParser?.buffer instanceof Buffer
      ? bridge.previewPublisher.streamParser.buffer.byteLength
      : undefined;
  return [
    `reason=${bridge.previewPublisher.startupReason ?? "-"}`,
    `pid=${bridge.previewPublisher.child?.pid ?? "?"}`,
    `alive=${bridge.previewPublisher.child ? "yes" : "no"}`,
    `first_stdout_after=${formatPreviewPublisherStartupElapsedMs(
      bridge.previewPublisher.startupFirstStdoutAtMs,
    )}`,
    `first_stdout_bytes=${
      typeof bridge.previewPublisher.startupFirstStdoutByteLength === "number"
        ? bridge.previewPublisher.startupFirstStdoutByteLength
        : "-"
    }`,
    bridge.previewPublisher.startupFirstStdoutHeaderText ?? "header=none",
    `stdout_bytes_total=${bridge.previewPublisher.startupStdoutBytesReceived ?? 0}`,
    `parser_buffer_bytes=${
      typeof parserBufferBytes === "number" ? parserBufferBytes : "-"
    }`,
    `first_event_after=${formatPreviewPublisherStartupElapsedMs(
      bridge.previewPublisher.startupFirstParsedEventAtMs,
    )}`,
    `first_event_type=${bridge.previewPublisher.startupFirstParsedEventType ?? "-"}`,
    `first_event_state=${bridge.previewPublisher.startupFirstParsedPreviewState ?? "-"}`,
    `first_event_status="${bridge.previewPublisher.startupFirstParsedStatusText ?? "-"}"`,
    `first_stderr_after=${formatPreviewPublisherStartupElapsedMs(
      bridge.previewPublisher.startupFirstStderrAtMs,
    )}`,
    `stderr_bytes_total=${bridge.previewPublisher.startupStderrBytesReceived ?? 0}`,
    `stderr_preview="${truncatePreviewPublisherStartupText(
      bridge.previewPublisher.stderrBuffer,
    ) || "-"}"`,
  ].join(" ");
}

function createInitialPreviewPublisherState() {
  return {
    child: undefined,
    exitPromise: Promise.resolve(),
    stderrBuffer: "",
    streamParser: new JetsonPreviewPublisherStreamParser(),
    sharedMemoryTransport: undefined,
    state: "unavailable",
    statusText: "Jetson preview publisher unavailable.",
    intentionalStopReason: undefined,
    latestFramePayload: undefined,
    latestFrameId: 0,
    lastConsumedFrameId: 0,
    lastAvailableFrameId: undefined,
    lastAvailableAtMs: undefined,
    latestSourceTimestampMs: undefined,
    latestSourceTimestampLabel: undefined,
    latestSourceAgeAtSenderMs: undefined,
    availabilityFpsObserved: undefined,
    supersededFrameDropCount: 0,
    lastSupersededDropLogAtMs: undefined,
    captureTransport: undefined,
    fallbackActive: undefined,
    liveSourceKind: undefined,
    previewOutputWidth: undefined,
    previewOutputHeight: undefined,
    previewJpegQuality: undefined,
    lowLatencyMode: undefined,
    singleEyeMode: undefined,
    pendingFrameWaiters: [],
    startupReady: false,
    resolveStartup: undefined,
    rejectStartup: undefined,
    startupPromise: undefined,
    startupReason: undefined,
    startupStartedAtMs: undefined,
    startupTimeoutMs: undefined,
    startupStdoutBytesReceived: 0,
    startupFirstStdoutAtMs: undefined,
    startupFirstStdoutByteLength: undefined,
    startupFirstStdoutHeaderText: undefined,
    startupFirstParsedEventAtMs: undefined,
    startupFirstParsedEventType: undefined,
    startupFirstParsedPreviewState: undefined,
    startupFirstParsedStatusText: undefined,
    startupFirstStderrAtMs: undefined,
    startupStderrBytesReceived: 0,
    stderrRelayCarryover: "",
  };
}

function computePreviewPairSignature(previewFramePair) {
  const leftBytes = Buffer.isBuffer(previewFramePair?.left?.bytes)
    ? previewFramePair.left.bytes
    : undefined;
  const rightBytes = Buffer.isBuffer(previewFramePair?.right?.bytes)
    ? previewFramePair.right.bytes
    : undefined;
  const leftSignature = computeSampledBufferSignature(leftBytes);
  const rightSignature = computeSampledBufferSignature(rightBytes);
  return `${leftSignature}:${rightSignature}`;
}

function computeSampledBufferSignature(buffer) {
  if (!Buffer.isBuffer(buffer) || buffer.length === 0) {
    return "none";
  }

  let hash = 0x811c9dc5;
  const sampleOffsets = [0, Math.max(0, Math.floor(buffer.length / 2) - 32), Math.max(0, buffer.length - 64)];
  for (const startOffset of sampleOffsets) {
    const endOffset = Math.min(buffer.length, startOffset + 64);
    for (let index = startOffset; index < endOffset; index += 1) {
      hash ^= buffer[index];
      hash = Math.imul(hash, 0x01000193) >>> 0;
    }
  }

  return `${buffer.length.toString(16)}-${hash.toString(16).padStart(8, "0")}`;
}

function resolveSingleEyeModeEnv() {
  const rawValue = process.env[SINGLE_EYE_MODE_ENV_VAR];
  if (typeof rawValue !== "string" || rawValue.trim().length === 0) {
    return undefined;
  }

  const normalized = rawValue.trim().toLowerCase();
  if (normalized !== "left" && normalized !== "right") {
    throw new Error(
      `${SINGLE_EYE_MODE_ENV_VAR} must be "left" or "right" when provided.`,
    );
  }
  return normalized;
}

function resolvePreviewPublisherFpsCap() {
  const rawValue = process.env[FORCE_MAX_FPS_ENV_VAR];
  if (typeof rawValue === "string" && rawValue.trim().length > 0) {
    const parsedValue = Number(rawValue.trim());
    if (!Number.isFinite(parsedValue) || parsedValue <= 0) {
      throw new Error(`${FORCE_MAX_FPS_ENV_VAR} must be a positive number.`);
    }
    return parsedValue;
  }

  if (envVarEnabled(LOW_LATENCY_MODE_ENV_VAR)) {
    return LOW_LATENCY_DEFAULT_FPS_CAP;
  }

  return undefined;
}

function buildPreviewPublisherChildEnv() {
  const childEnv = {
    ...process.env,
  };
  const singleEyeMode = resolveSingleEyeModeEnv();
  if (
    singleEyeMode &&
    (typeof childEnv[PREVIEW_SINGLE_EYE_ENV_VAR] !== "string" ||
      childEnv[PREVIEW_SINGLE_EYE_ENV_VAR].trim().length === 0)
  ) {
    childEnv[PREVIEW_SINGLE_EYE_ENV_VAR] = singleEyeMode;
  }
  return childEnv;
}

function resolvePreviewPublisherFps(bridge) {
  const requestedFps = bridge.options.fps;
  const fpsCap = resolvePreviewPublisherFpsCap();
  if (
    typeof requestedFps === "number" &&
    Number.isFinite(requestedFps) &&
    requestedFps > 0
  ) {
    return typeof fpsCap === "number" ? Math.min(requestedFps, fpsCap) : requestedFps;
  }

  const runtimeFps =
    bridge.profileDescription?.fps ??
    bridge.effectiveConfig?.camera?.fps ??
    bridge.effectiveConfig?.active_profile?.fps;
  if (typeof runtimeFps === "number" && Number.isFinite(runtimeFps) && runtimeFps > 0) {
    return typeof fpsCap === "number" ? Math.min(runtimeFps, fpsCap) : runtimeFps;
  }

  return typeof fpsCap === "number" ? fpsCap : 1;
}

class PreviewBridgeProbe {
  constructor(options) {
    this.targetFrames = options.targetFrames;
    this.summaryPath = options.summaryPath;
    this.availableTimestampsMs = [];
    this.consumedTimestampsMs = [];
    this.availableWithPendingWaiterCount = 0;
    this.availableWithoutPendingWaiterCount = 0;
    this.overwroteUnconsumedLatestCount = 0;
    this.waiterConsumedCount = 0;
    this.latestConsumedCount = 0;
    this.skippedConsumedFrameCount = 0;
    this.lastConsumedFrameId = undefined;
    this.summaryWritten = false;
  }

  recordAvailableFrame(options) {
    if (typeof options.availableAtMs === "number" && Number.isFinite(options.availableAtMs)) {
      this.availableTimestampsMs.push(options.availableAtMs);
    }
    if (options.hasPendingWaiters) {
      this.availableWithPendingWaiterCount += 1;
    } else {
      this.availableWithoutPendingWaiterCount += 1;
    }
    if (options.overwroteUnconsumedLatest) {
      this.overwroteUnconsumedLatestCount += 1;
    }
  }

  recordConsumedFrame(options) {
    if (typeof options.consumedAtMs === "number" && Number.isFinite(options.consumedAtMs)) {
      this.consumedTimestampsMs.push(options.consumedAtMs);
    }
    if (options.source === "waiter") {
      this.waiterConsumedCount += 1;
    } else {
      this.latestConsumedCount += 1;
    }
    if (
      typeof options.frameId === "number" &&
      Number.isFinite(options.frameId) &&
      typeof this.lastConsumedFrameId === "number"
    ) {
      this.skippedConsumedFrameCount += Math.max(
        0,
        Math.round(options.frameId) - this.lastConsumedFrameId - 1,
      );
    }
    if (typeof options.frameId === "number" && Number.isFinite(options.frameId)) {
      this.lastConsumedFrameId = Math.max(0, Math.round(options.frameId));
    }
    if (
      !this.summaryWritten &&
      this.consumedTimestampsMs.length >= this.targetFrames
    ) {
      this.writeSummary();
    }
  }

  flushSummary() {
    if (this.summaryWritten) {
      return;
    }
    this.writeSummary();
  }

  writeSummary() {
    this.summaryWritten = true;
    const payload = {
      targetFrames: this.targetFrames,
      previewFrameAvailable: summarizeEventCadence(this.availableTimestampsMs),
      previewFrameConsumed: summarizeEventCadence(this.consumedTimestampsMs),
      availableWithPendingWaiterCount: this.availableWithPendingWaiterCount,
      availableWithoutPendingWaiterCount: this.availableWithoutPendingWaiterCount,
      overwroteUnconsumedLatestCount: this.overwroteUnconsumedLatestCount,
      waiterConsumedCount: this.waiterConsumedCount,
      latestConsumedCount: this.latestConsumedCount,
      skippedConsumedFrameCount: this.skippedConsumedFrameCount,
    };
    fs.mkdirSync(path.dirname(this.summaryPath), { recursive: true });
    fs.writeFileSync(this.summaryPath, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
  }
}

function resolvePreviewBridgeProbe() {
  if (!envVarEnabled(PREVIEW_BRIDGE_PROBE_ENABLED_ENV_VAR)) {
    return undefined;
  }

  const targetFrames = resolvePositiveIntegerEnv(
    PREVIEW_BRIDGE_PROBE_TARGET_FRAMES_ENV_VAR,
    DEFAULT_PREVIEW_BRIDGE_PROBE_TARGET_FRAMES,
  );
  const summaryPath = process.env[PREVIEW_BRIDGE_PROBE_SUMMARY_PATH_ENV_VAR];
  if (typeof summaryPath !== "string" || summaryPath.trim().length === 0) {
    throw new Error(
      `${PREVIEW_BRIDGE_PROBE_SUMMARY_PATH_ENV_VAR} must be set when ${PREVIEW_BRIDGE_PROBE_ENABLED_ENV_VAR} is enabled.`,
    );
  }

  return new PreviewBridgeProbe({
    targetFrames,
    summaryPath: path.resolve(summaryPath.trim()),
  });
}

function envVarEnabled(name) {
  const value = process.env[name];
  if (typeof value !== "string") {
    return false;
  }

  const normalized = value.trim().toLowerCase();
  return !["", "0", "false", "no", "off"].includes(normalized);
}

function resolvePositiveIntegerEnv(name, defaultValue) {
  const rawValue = process.env[name];
  if (typeof rawValue !== "string" || rawValue.trim().length === 0) {
    return defaultValue;
  }

  const resolvedValue = Number.parseInt(rawValue.trim(), 10);
  if (!Number.isFinite(resolvedValue) || resolvedValue <= 0) {
    throw new Error(`${name} must be a positive integer.`);
  }
  return resolvedValue;
}

function summarizeEventCadence(timestampsMs) {
  const orderedTimestamps = timestampsMs.filter(
    (value) => typeof value === "number" && Number.isFinite(value),
  );
  const intervalsMs = [];
  for (let index = 1; index < orderedTimestamps.length; index += 1) {
    const intervalMs = orderedTimestamps[index] - orderedTimestamps[index - 1];
    if (intervalMs > 0) {
      intervalsMs.push(intervalMs);
    }
  }

  return {
    eventCount: orderedTimestamps.length,
    achievedFpsAvg:
      intervalsMs.length > 0
        ? roundNumber(1000 / (intervalsMs.reduce((sum, value) => sum + value, 0) / intervalsMs.length))
        : undefined,
    intervalMs: summarizeNumberSeries(intervalsMs),
    stallCountOver50ms: intervalsMs.filter((value) => value > 50).length,
    stallCountOver75ms: intervalsMs.filter((value) => value > 75).length,
  };
}

function summarizeNumberSeries(values) {
  const numbers = values
    .filter((value) => typeof value === "number" && Number.isFinite(value))
    .sort((a, b) => a - b);
  if (numbers.length === 0) {
    return undefined;
  }

  const percentile = (fraction) => {
    const index = Math.min(
      numbers.length - 1,
      Math.max(0, Math.ceil(numbers.length * fraction) - 1),
    );
    return numbers[index];
  };
  const average = numbers.reduce((sum, value) => sum + value, 0) / numbers.length;
  return {
    count: numbers.length,
    min: roundNumber(numbers[0]),
    p50: roundNumber(percentile(0.5)),
    p95: roundNumber(percentile(0.95)),
    p99: roundNumber(percentile(0.99)),
    max: roundNumber(numbers[numbers.length - 1]),
    avg: roundNumber(average),
  };
}

function roundNumber(value) {
  return Math.round(value * 100) / 100;
}

function updateObservedFpsEstimate(options) {
  const { previousEstimate, intervalMs } = options;
  if (
    typeof intervalMs !== "number" ||
    !Number.isFinite(intervalMs) ||
    intervalMs <= 0
  ) {
    return previousEstimate;
  }

  const instantFps = 1000 / intervalMs;
  if (
    typeof previousEstimate !== "number" ||
    !Number.isFinite(previousEstimate) ||
    previousEstimate <= 0
  ) {
    return roundNumber(instantFps);
  }

  return roundNumber((previousEstimate * 0.8) + (instantFps * 0.2));
}

function resolvePreviewWaitTimeoutMs(bridge) {
  const effectiveFrameIntervalMs =
    typeof bridge.effectiveFrameIntervalMs === "number" &&
    Number.isFinite(bridge.effectiveFrameIntervalMs) &&
    bridge.effectiveFrameIntervalMs > 0
      ? bridge.effectiveFrameIntervalMs
      : 1000 / resolvePreviewPublisherFps(bridge);
  return Math.max(1000, Math.round(effectiveFrameIntervalMs * 4));
}

function resolvePreviewStartupTimeoutMs(bridge) {
  return Math.max(3000, resolvePreviewWaitTimeoutMs(bridge));
}

function buildBridgePreviewLifecycleText(bridge, prefix) {
  const profileName =
    bridge.profileDescription?.name ?? bridge.effectiveConfig?.active_profile?.name;
  return [prefix, profileName ? `profile=${profileName}` : undefined]
    .filter((part) => typeof part === "string" && part.length > 0)
    .join(" ");
}

function resolvePreviewPublisherLifecycleState(reason) {
  if (reason === "recording_active") {
    return "unavailable";
  }
  if (reason === "bridge_stop") {
    return "stopped";
  }
  return "starting";
}

function resolvePreviewPublisherStopText(bridge, reason) {
  switch (reason) {
    case "recording_active":
      return "Jetson preview unavailable while stereo recording is active.";
    case "bridge_stop":
      return "Jetson runtime preview bridge backend stopped.";
    case "snapshot":
      return "Jetson preview publisher paused for a bounded snapshot action.";
    case "preflight":
      return "Jetson preview publisher paused for Jetson preflight.";
    case "profile switch":
      return "Jetson preview publisher paused while the Jetson runtime profile changes.";
    case "startup_failure":
      return "Jetson preview publisher stopped because startup failed.";
    default:
      return "Jetson preview publisher paused.";
  }
}

function buildPreviewPublisherExitText(exitCode, signal, stderr) {
  const exitCodeText =
    exitCode === undefined || exitCode === null ? "unknown" : String(exitCode);
  const signalText =
    typeof signal === "string" && signal.length > 0 ? ` signal=${signal}` : "";
  const detailText = sanitizeText(stderr);
  return [
    `Jetson preview publisher exited unexpectedly (code=${exitCodeText}${signalText}).`,
    detailText.length > 0 ? detailText : undefined,
  ]
    .filter((part) => typeof part === "string" && part.length > 0)
    .join(" ");
}
