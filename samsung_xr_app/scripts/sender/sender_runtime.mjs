import process from "node:process";
import { WebSocket, WebSocketServer } from "ws";
import {
  buildCapabilitiesEnvelope,
  buildErrorEnvelope,
  buildSourceStatusEnvelope,
  buildStereoFrameEnvelope,
  buildTransportStatusEnvelope,
  createJetsonCapabilitiesPayload,
} from "../../jetson_sender_helpers.mjs";
import { createFrameProvider } from "./frame_provider_factory.mjs";
import { parseSenderControlCommand } from "./control_message_protocol.mjs";
import { createIrIlluminatorController } from "./ir/ir_illuminator_controller_factory.mjs";
import {
  formatRecentCaptureEvent,
  shouldDropHeartbeat,
} from "./fault_injection.mjs";
import {
  createImageFrameFromBuffer,
  createProtocolImagePayload,
} from "./frame_provider_support.mjs";
import { encodeBinaryStereoFrameMessage } from "./jetson_binary_stereo_frame_message.mjs";
import { parseSenderCliArgs } from "./sender_config.mjs";
import { createThermalFrameProvider } from "./thermal/thermal_frame_provider_factory.mjs";

const MIN_SOURCE_STATUS_HEARTBEAT_INTERVAL_MS = 250;
const MAX_SOURCE_STATUS_HEARTBEAT_INTERVAL_MS = 1000;
const SAME_REMOTE_PREVIEW_HANDOFF_WAIT_MS = 750;
const SAME_REMOTE_PREVIEW_SESSION_PRESERVE_MS = 5000;
const PREVIEW_OWNERSHIP_RECHECK_INTERVAL_MS = 25;
const SOCKET_BINARY_DEBUG_SAMPLE_LIMIT = 3;
const SOCKET_CLOSE_REASON_PREVIEW_CHARS = 160;
const SIGNAL_SHUTDOWN_FORCE_SOCKET_CLOSE_DELAY_MS = 1000;
const SIGNAL_SHUTDOWN_GRACE_MS = 4000;
const JETSON_FRAME_TIMING_LOG_INTERVAL_MS = 1000;
const JETSON_BACKLOG_DETECTED_THRESHOLD_MS = 500;
const JETSON_BACKLOG_SEVERE_THRESHOLD_MS = 1000;
const JETSON_FRAME_TIMING_MAX_REASONABLE_MS = 60_000;
const LOW_LATENCY_MODE_ENV_VAR = "NEVEX_XR_LOW_LATENCY_MODE";
const SINGLE_EYE_MODE_ENV_VAR = "NEVEX_XR_SINGLE_EYE_MODE";
const REQUIRE_APPSINK_LIVE_ENV_VAR = "NEVEX_XR_REQUIRE_APPSINK_LIVE";
const REQUIRE_FRESH_FRAMES_ENV_VAR = "NEVEX_XR_REQUIRE_FRESH_FRAMES";
const SINGLE_EYE_MODE_LEFT = "left";
const SINGLE_EYE_MODE_RIGHT = "right";
const JPEG_QUALITY_ENV_VAR = "NEVEX_XR_JPEG_QUALITY";
const MAX_WIDTH_ENV_VAR = "NEVEX_XR_MAX_WIDTH";
const MAX_HEIGHT_ENV_VAR = "NEVEX_XR_MAX_HEIGHT";
const FORCE_MAX_FPS_ENV_VAR = "NEVEX_XR_FORCE_MAX_FPS";
const LOW_LATENCY_DEFAULT_FPS_CAP = 30;
const LOW_LATENCY_CAPTURE_STALL_THRESHOLD_MS = 300;
const DEFAULT_CAPTURE_STALL_THRESHOLD_MS = 750;
const GAIN_CHANGE_STALL_WINDOW_MS = 3000;
const LOW_LATENCY_SOURCE_STATUS_INTERVAL_MS = 1000;
const SUPPRESSED_EYE_PLACEHOLDER_WIDTH = 2;
const SUPPRESSED_EYE_PLACEHOLDER_HEIGHT = 2;
const SUPPRESSED_EYE_PLACEHOLDER_BYTES = Buffer.from(
  "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABQODxIPDRQSEBIXFRQYHjIhHhwcHj0sLiQySUBMS0dARkVQWnNiUFVtVkVGZIhlbXd7gYKBTmCNl4x9lnN+gXz/2wBDARUXFx4aHjshITt8U0ZTfHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHz/wAARCAACAAIDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDjKKKKAP/Z",
  "base64",
);
const SOURCE_STATUS_CAMERA_TELEMETRY_NON_NEGATIVE_NUMBER_FIELDS = new Set([
  "capturesAttempted",
  "capturesSucceeded",
  "capturesFailed",
  "consecutiveFailureCount",
  "lastSuccessfulCaptureTime",
  "lastCaptureDurationMs",
  "averageCaptureDurationMs",
  "effectiveFrameIntervalMs",
  "captureRetryCount",
  "captureRetryDelayMs",
  "recentRetryAttempts",
  "currentRetryAttempt",
  "transientFailureCount",
  "recoveryCount",
  "lastRecoveryTime",
  "lastTerminalFailureTime",
  "replayCurrentIndex",
  "replayFrameCount",
  "replayManifestErrorCount",
  "replayManifestWarningCount",
  "replayRecordedTimestamp",
  "replayDelayUntilNextMs",
  "replayScaledDelayUntilNextMs",
  "replayTimingOffsetMs",
  "replayNominalLoopDurationMs",
  "replayScaledLoopDurationMs",
  "inputWidth",
  "inputHeight",
  "outputWidth",
  "outputHeight",
  "effectiveFps",
  "recordDurationSeconds",
  "testDurationSeconds",
  "queueMaxSizeBuffers",
  "artifactSizeBytes",
  "preflightPassCount",
  "preflightWarnCount",
  "preflightFailCount",
  "preflightCriticalFailCount",
]);

export async function startJetsonSenderRuntime(config) {
  const server = new WebSocketServer({
    host: config.host,
    port: config.port,
    path: config.path,
  });
  const activeConnectionShutdowns = new Set();
  const previewOwnershipState = createPreviewOwnershipState();
  const signalHandlers = new Map();
  let signalShutdownPromise;

  server.on("connection", (socket, request) => {
    const remoteAddress = resolveClientRemoteAddress(request);
    void handleClientConnection({
      socket,
      config,
      connectionId: previewOwnershipState.nextConnectionId++,
      remoteAddress,
      remoteLabel: `${remoteAddress ?? "unknown"}:${request.socket.remotePort ?? "?"}`,
      activeConnectionShutdowns,
      previewOwnershipState,
    }).catch((error) => {
      console.error("[sender-prototype] unhandled client connection error:", error);
    });
  });

  server.on("error", (error) => {
    console.error("[sender-prototype] server error:", error);
  });

  const removeSignalHandlers = () => {
    for (const [signal, handler] of signalHandlers) {
      process.removeListener(signal, handler);
    }
    signalHandlers.clear();
  };

  server.once("close", removeSignalHandlers);

  const shutdownOnSignal = (signal) => {
    if (signalShutdownPromise) {
      return signalShutdownPromise;
    }

    console.log(`[sender-prototype] shutting down on ${signal}`);
    signalShutdownPromise = (async () => {
      const serverClosedPromise = new Promise((resolve) => {
        try {
          server.close(() => {
            resolve(undefined);
          });
        } catch {
          resolve(undefined);
        }
      });

      const connectionShutdownPromises = Array.from(activeConnectionShutdowns, (shutdownConnection) => {
        return Promise.resolve()
          .then(() => shutdownConnection())
          .catch(() => {});
      });

      for (const client of server.clients) {
        try {
          client.close(1001, "server_shutdown");
        } catch {}
      }

      const forceSocketCloseTimer = setTimeout(() => {
        for (const client of server.clients) {
          if (client.readyState !== WebSocket.CLOSED) {
            try {
              client.terminate();
            } catch {}
          }
        }
      }, SIGNAL_SHUTDOWN_FORCE_SOCKET_CLOSE_DELAY_MS);
      forceSocketCloseTimer.unref?.();

      const shutdownDeadlinePromise = new Promise((resolve) => {
        const deadlineTimer = setTimeout(() => {
          resolve(undefined);
        }, SIGNAL_SHUTDOWN_GRACE_MS);
        deadlineTimer.unref?.();
      });

      await Promise.race([
        Promise.allSettled([serverClosedPromise, ...connectionShutdownPromises]),
        shutdownDeadlinePromise,
      ]);
      await disposePreservedWarmPreviewSession({
        previewOwnershipState,
        reason: `server_shutdown_${signal.toLowerCase()}`,
      }).catch(() => {});

      clearTimeout(forceSocketCloseTimer);
      removeSignalHandlers();
      process.exit(0);
    })().catch((error) => {
      console.error(`[sender-prototype] shutdown on ${signal} failed:`, error);
      removeSignalHandlers();
      process.exit(1);
    });

    return signalShutdownPromise;
  };

  for (const signal of ["SIGINT", "SIGTERM"]) {
    const handler = () => {
      void shutdownOnSignal(signal);
    };
    signalHandlers.set(signal, handler);
    process.on(signal, handler);
  }

  return server;
}

export const startJetsonSenderPrototype = startJetsonSenderRuntime;

export function logJetsonSenderRuntimeStartup(config) {
  console.log(
    `[sender-prototype] listening on ws://${config.host}:${config.port}${config.path}`,
  );
  console.log(
    `[sender-prototype] sender: ${config.senderName} ${config.senderVersion}`,
  );
  console.log(
    `[sender-prototype] provider: ${config.provider} | fps: ${config.fps.toFixed(2)} | image mode: ${config.imageMode}`,
  );
  if (config.healthLog) {
    console.log(
      `[sender-prototype] health logging: enabled (compact, every ${config.healthLogIntervalMs} ms)`,
    );
  }
  if (config.thermalSimulated) {
    console.log(
      `[sender-prototype] thermal simulation: enabled (${config.thermalFrameWidth}x${config.thermalFrameHeight} @ ${config.thermalFrameRate} FPS, mode=${config.thermalOverlayMode})`,
    );
  }
  if (config.irSimulated) {
    console.log(
      `[sender-prototype] IR illuminator simulation: enabled (level=${config.irLevel}/${config.irMaxLevel}, enabled=${config.irEnabled ? "true" : "false"})`,
    );
  }

  if (config.provider === "still") {
    console.log(`[sender-prototype] left image: ${config.leftImagePath}`);
    console.log(`[sender-prototype] right image: ${config.rightImagePath}`);
    return;
  }

  if (config.provider === "sequence") {
    console.log(
      `[sender-prototype] left sequence: ${config.leftSequenceFiles.length > 0 ? config.leftSequenceFiles.join(", ") : config.leftSequenceDir}`,
    );
    console.log(
      `[sender-prototype] right sequence: ${config.rightSequenceFiles.length > 0 ? config.rightSequenceFiles.join(", ") : config.rightSequenceDir}`,
    );
    console.log(
      `[sender-prototype] sequence loop: ${config.sequenceLoop ? "enabled" : "disabled"}`,
    );
    return;
  }

  if (config.provider === "camera") {
    const leftCameraTarget =
      config.captureBackend === "replay"
        ? formatReplayInputConfig(config.leftReplayFiles, config.leftReplayDir)
        : config.leftCameraDevice ?? String(config.leftCameraId);
    const rightCameraTarget =
      config.captureBackend === "replay"
        ? formatReplayInputConfig(config.rightReplayFiles, config.rightReplayDir)
        : config.rightCameraDevice ?? String(config.rightCameraId);
    console.log(
      `[sender-prototype] camera provider: backend=${config.captureBackend}, profile=${config.cameraProfile}, left=${leftCameraTarget}, right=${rightCameraTarget}, capture=${config.captureWidth}x${config.captureHeight}`,
    );
    console.log(
      `[sender-prototype] camera settings: timeout=${config.captureTimeoutMs}ms, jpeg quality=${config.captureJpegQuality}, warm-up=${config.captureWarmupFrames}, retries=${config.captureRetryCount} x ${config.captureRetryDelayMs}ms, fps=${config.fps.toFixed(2)}`,
    );
    if (config.captureBackend === "simulated") {
      console.log(
        "[sender-prototype] simulated camera backend active: camera-mode rehearsal will run without Linux, /dev/video devices, or gst-launch.",
      );
    }
    if (config.captureBackend === "replay") {
      console.log(
        `[sender-prototype] replay camera backend active: left=${formatReplayInputConfig(config.leftReplayFiles, config.leftReplayDir)}, right=${formatReplayInputConfig(config.rightReplayFiles, config.rightReplayDir)}, loop=${config.replayLoop ? "enabled" : "disabled"}, timing=${config.replayFpsMode}, time-scale=${config.replayTimeScale}x${config.replayManifestPath ? `, manifest=${config.replayManifestPath}` : ""}`,
      );
    }
    if (config.captureBackend === "jetson") {
      console.log(
        `[sender-prototype] jetson runtime bridge active: app=${config.jetsonRuntimeAppPath}, config=${config.jetsonRuntimeConfigPath}, profile=${config.jetsonRuntimeProfile ?? "default_from_runtime"}, preflight_on_start=${config.jetsonRunPreflightOnStart ? "true" : "false"}`,
      );
      if (config.jetsonPreviewEnabled) {
        console.log(
          `[sender-prototype] jetson preview bridge active: a persistent Jetson-owned preview publisher will keep one warm preview pipeline active and deliver Jetson-authored left/right JPEG preview pairs through shared-memory ring-buffer slots while stdout carries only framed metadata; the sender now lazily reads slots with reusable scratch buffers at ${config.fps.toFixed(2)} FPS target using ${config.imageMode} payloads${config.imageMode === "binary_frame" ? " so preview JPEGs can cross the sender-to-XR WebSocket hop without base64/data_url string materialization" : ""}.`,
        );
      } else {
        console.log(
          "[sender-prototype] jetson backend mode: diagnostics and bounded snapshot/record actions are live; continuous stereo_frame transport is intentionally disabled in this bridge mode.",
        );
      }
    }
    if (config.faultInjectEveryNCaptures > 0) {
      console.warn(
        `[sender-prototype] fault injection: capture every ${config.faultInjectEveryNCaptures}, failures=${config.faultInjectFailureCount}, mode=${config.faultInjectMode}, start-after=${config.faultInjectStartAfterCaptures}`,
      );
    }
    if (config.faultInjectHeartbeatDrop) {
      console.warn(
        `[sender-prototype] fault injection: dropping source_status after ${config.faultInjectHeartbeatDropAfterMs}ms`,
      );
    }
    return;
  }

  console.log("[sender-prototype] generated provider: dynamic SVG test patterns.");
}

export const logSenderStartup = logJetsonSenderRuntimeStartup;

export async function runJetsonSenderRuntimeCli(
  argv = process.argv.slice(2),
) {
  const config = parseSenderCliArgs(argv);
  logJetsonSenderRuntimeStartup(config);
  await startJetsonSenderRuntime(config);
  return config;
}

async function handleClientConnection(options) {
  const {
    socket,
    config: baseConfig,
    connectionId,
    remoteAddress,
    remoteLabel,
    activeConnectionShutdowns,
    previewOwnershipState,
  } = options;
  const previewAccess = await resolvePreviewAccessForConnection({
    config: baseConfig,
    connectionId,
    remoteAddress,
    remoteLabel,
    previewOwnershipState,
  });
  if (previewAccess.rejectConnection) {
    console.log(
      `[sender-prototype] preview reconnect rejected for ${remoteLabel}: ${previewAccess.rejectionReasonText ?? "preview handoff failed"}.`,
    );
    try {
      socket.close(1013, "preview_handoff_failed");
    } catch {}
    return;
  }
  const config = previewAccess.connectionConfig;
  const previewRuntimeSession =
    previewAccess.reusedPreviewRuntimeSession ??
    (shouldManageWarmPreviewSession({
      config,
      previewOwnerClaimed: previewAccess.previewOwnerClaimed,
    })
      ? createWarmPreviewSession({
          connectionId,
          config,
          remoteAddress,
          remoteLabel,
        })
      : undefined);
  const frameProvider = previewRuntimeSession?.frameProvider ?? createFrameProvider(config);
  const thermalFrameProvider =
    previewRuntimeSession?.thermalFrameProvider ??
    createThermalFrameProvider(config);
  const irIlluminatorController =
    previewRuntimeSession?.irIlluminatorController ??
    createIrIlluminatorController(config);
  const reusedWarmPreviewSession = Boolean(previewAccess.reusedPreviewRuntimeSession);
  const lowLatencyModeEnabled = envVarEnabled(LOW_LATENCY_MODE_ENV_VAR);
  const singleEyeMode = resolveSingleEyeMode();
  const requireAppsinkLive = envVarEnabled(REQUIRE_APPSINK_LIVE_ENV_VAR);
  const requireFreshFrames = envVarEnabled(REQUIRE_FRESH_FRAMES_ENV_VAR);
  const forcedMaxFps = resolveForcedMaxFps({
    lowLatencyModeEnabled,
  });
  let sequence = 0;
  let frameId = 0;
  let frameTimer;
  let sourceStatusTimer;
  let healthLogTimer;
  let lastHealthTransitionKey;
  let heartbeatDropLogged = false;
  let warnedOversize = false;
  let clientShuttingDown = false;
  let shutdownPromise;
  let shutdownLogEmitted = false;
  let lastSenderFrameReadyAtMs;
  let senderObservedSendFps;
  let lastPreviewFrameIdSent;
  let lastFrameTimingLogAtMs;
  let supersededBeforeEncodeDropCount = 0;
  let supersededDuringEncodeDropCount = 0;
  let prePublishDropCount = 0;
  let backlogDetectedCount = 0;
  let backlogSevereCount = 0;
  let captureStallCount = 0;
  let captureStallActive = false;
  let captureStallDetectedAtMs;
  let lastCaptureTsMsSeen;
  let lastCaptureTsAdvancedAtMs;
  let lastGainChangeAtMs;
  let lastLowLatencySourceStatusAtMs;
  let previewOwnerClaimed = previewAccess.previewOwnerClaimed;
  const connectionStartedAtMs = Date.now();
  const socketBinaryDebug = {
    jsonSendSuccessCount: 0,
    jsonSendErrorCount: 0,
    firstJsonSendSuccessAtMs: undefined,
    firstJsonSendSuccessType: undefined,
    firstJsonSendSuccessBytes: undefined,
    lastJsonSendSuccessAtMs: undefined,
    lastJsonSendSuccessType: undefined,
    binarySendAttemptCount: 0,
    binarySendSuccessCount: 0,
    binarySendErrorCount: 0,
    firstBinarySendAttemptAtMs: undefined,
    firstBinarySendAttemptFrameId: undefined,
    firstBinarySendAttemptPreviewFrameId: undefined,
    firstBinarySendAttemptBytes: undefined,
    firstBinarySendSuccessAtMs: undefined,
    firstBinarySendSuccessFrameId: undefined,
    firstBinarySendSuccessPreviewFrameId: undefined,
    firstBinarySendSuccessBytes: undefined,
    firstBinarySendErrorAtMs: undefined,
    firstBinarySendErrorFrameId: undefined,
    firstBinarySendErrorPreviewFrameId: undefined,
    firstBinarySendErrorBytes: undefined,
    firstBinarySendErrorCode: undefined,
    firstBinarySendErrorMessage: undefined,
    closeObservedAtMs: undefined,
    closeCode: undefined,
    closeReason: undefined,
    firstSocketErrorAtMs: undefined,
    firstSocketErrorCode: undefined,
    firstSocketErrorMessage: undefined,
  };

  const resolveConnectionElapsedMs = (timestampMs = Date.now()) => {
    return Math.max(0, Math.round(timestampMs - connectionStartedAtMs));
  };

  if (typeof forcedMaxFps === "number" && Number.isFinite(forcedMaxFps)) {
    console.log(
      `[sender-latency] forced max fps active for ${remoteLabel}: ${forcedMaxFps.toFixed(2)} via ${FORCE_MAX_FPS_ENV_VAR}`,
    );
  }
  if (lowLatencyModeEnabled) {
    console.log(
      `[sender-latency] JETSON LOW LATENCY MODE enabled for ${remoteLabel}: fps_cap=${
        typeof forcedMaxFps === "number" ? forcedMaxFps : "-"
      } jpeg_quality=${process.env[JPEG_QUALITY_ENV_VAR] ?? "auto"} max_width=${
        process.env[MAX_WIDTH_ENV_VAR] ?? "auto"
      } max_height=${process.env[MAX_HEIGHT_ENV_VAR] ?? "auto"}`,
    );
  }
  if (singleEyeMode) {
    console.log(
      `[sender-latency] JETSON SINGLE EYE MODE enabled eye=${singleEyeMode} for ${remoteLabel}`,
    );
  }
  if (requireAppsinkLive) {
    console.log(
      `[sender-live-path] JETSON LIVE PATH REQUIRE_APPSINK enabled env=${REQUIRE_APPSINK_LIVE_ENV_VAR} for ${remoteLabel}`,
    );
  }
  if (requireFreshFrames) {
    console.log(
      `[sender-preview-freshness] JETSON REQUIRE FRESH FRAMES enabled env=${REQUIRE_FRESH_FRAMES_ENV_VAR} for ${remoteLabel}`,
    );
  }

  const truncateSocketDebugText = (value) => {
    if (typeof value !== "string" || value.length === 0) {
      return "-";
    }

    const normalized = value.replace(/\s+/g, " ").trim();
    if (normalized.length <= SOCKET_CLOSE_REASON_PREVIEW_CHARS) {
      return normalized;
    }
    return `${normalized.slice(0, SOCKET_CLOSE_REASON_PREVIEW_CHARS - 3)}...`;
  };

  const resolveSocketCloseReasonText = (reason) => {
    if (Buffer.isBuffer(reason)) {
      return truncateSocketDebugText(reason.toString("utf8"));
    }
    if (typeof reason === "string") {
      return truncateSocketDebugText(reason);
    }
    return "-";
  };

  const resolveBinaryByteLength = (value) => {
    if (Buffer.isBuffer(value)) {
      return value.length;
    }
    if (value && typeof value === "object" && typeof value.byteLength === "number") {
      return value.byteLength;
    }
    return 0;
  };

  const resolveLatestGeneratedPreviewFrameId = () => {
    if (!frameProvider || typeof frameProvider.getStatus !== "function") {
      return undefined;
    }

    const providerStatus = frameProvider.getStatus();
    const latestPreviewFrameId = resolveFiniteNumberMetadata(
      providerStatus?.previewLatestFrameId,
      providerStatus?.previewLastAvailableFrameId,
    );
    return latestPreviewFrameId === undefined
      ? undefined
      : Math.max(0, Math.round(latestPreviewFrameId));
  };

  const resolveProviderCaptureTsMs = (providerFrame) => {
    if (!providerFrame || typeof providerFrame !== "object") {
      return undefined;
    }

    const extras =
      providerFrame.extras && typeof providerFrame.extras === "object"
        ? providerFrame.extras
        : {};
    return resolveFiniteNumberMetadata(
      extras.captureTsMs,
      extras.capture_ts_ms,
      extras.capturePtsMs,
      extras.previewCapturePtsMs,
      extras.previewLeftReceivedAtMs,
      extras.previewRightReceivedAtMs,
      extras.previewReceivedMs,
      extras.previewPairTimestampMs,
      providerFrame.timestampMs,
    );
  };

  const buildSuppressedEyeFrame = (eye) => {
    const eyeLabel = eye === "left" ? "LEFT" : "RIGHT";
    return createImageFrameFromBuffer({
      bytes: SUPPRESSED_EYE_PLACEHOLDER_BYTES,
      mimeType: "image/jpeg",
      width: SUPPRESSED_EYE_PLACEHOLDER_WIDTH,
      height: SUPPRESSED_EYE_PLACEHOLDER_HEIGHT,
      sourceLabel: `suppressed-${eye}.jpg`,
      title: "Low-latency single-eye placeholder",
      markerText: `${eyeLabel} SUPPRESSED`,
      backgroundHex: "#000000",
      accentHex: "#202020",
      metadata: {
        eye,
        suppressedBySingleEyeMode: true,
      },
    });
  };

  const applySingleEyeModeToProviderFrame = (providerFrame) => {
    if (!singleEyeMode || !providerFrame?.left || !providerFrame?.right) {
      return providerFrame;
    }

    const selectedEyeFrame =
      singleEyeMode === SINGLE_EYE_MODE_LEFT
        ? providerFrame.left
        : providerFrame.right;
    const leftFrame =
      singleEyeMode === SINGLE_EYE_MODE_LEFT
        ? selectedEyeFrame
        : buildSuppressedEyeFrame("left");
    const rightFrame =
      singleEyeMode === SINGLE_EYE_MODE_RIGHT
        ? selectedEyeFrame
        : buildSuppressedEyeFrame("right");
    return {
      ...providerFrame,
      tags: [...(providerFrame.tags ?? []), `single_eye:${singleEyeMode}`],
      extras: {
        ...(providerFrame.extras ?? {}),
        singleEyeMode,
        lowLatencyMode: lowLatencyModeEnabled,
      },
      left: leftFrame,
      right: rightFrame,
    };
  };

  const maybeSendPerFrameSourceStatus = (nextFrameId, providerFrame) => {
    if (
      lowLatencyModeEnabled &&
      typeof lastLowLatencySourceStatusAtMs === "number" &&
      Date.now() - lastLowLatencySourceStatusAtMs <
        LOW_LATENCY_SOURCE_STATUS_INTERVAL_MS
    ) {
      return;
    }
    lastLowLatencySourceStatusAtMs = Date.now();
    sendSourceStatus(
      {
        lastFrameId: nextFrameId,
        lastTimestampMs: providerFrame.timestampMs,
      },
      providerFrame.timestampMs,
    );
  };

  const resetPreviewBacklog = ({ reason, previewFrameId, captureTsMs }) => {
    if (frameProvider && typeof frameProvider.resetPreviewBacklog === "function") {
      try {
        frameProvider.resetPreviewBacklog({
          reason,
          previewFrameId,
          captureTsMs,
        });
      } catch (error) {
        console.warn(
          `[sender-latency] JETSON BACKLOG RESET failure reason=${reason} error="${
            error instanceof Error ? error.message : String(error)
          }"`,
        );
      }
    }
    console.warn(
      `[sender-latency] JETSON BACKLOG RESET ${reason} preview_frame_id=${
        previewFrameId ?? "-"
      } capture_ts_ms=${captureTsMs ?? "-"}`,
    );
  };

  const maybeHandleCaptureStall = ({
    previewFrameId,
    captureTsMs,
    senderFrameReadyAtMs,
  }) => {
    if (typeof captureTsMs !== "number" || !Number.isFinite(captureTsMs)) {
      return false;
    }

    if (captureTsMs !== lastCaptureTsMsSeen) {
      if (captureStallActive) {
        console.warn(
          `[sender-latency] JETSON CAPTURE RECOVERY capture_ts_ms=${captureTsMs} preview_frame_id=${
            previewFrameId ?? "-"
          } stall_ms=${Math.max(
            0,
            senderFrameReadyAtMs - (captureStallDetectedAtMs ?? senderFrameReadyAtMs),
          )}`,
        );
      }
      captureStallActive = false;
      captureStallDetectedAtMs = undefined;
      lastCaptureTsMsSeen = captureTsMs;
      lastCaptureTsAdvancedAtMs = senderFrameReadyAtMs;
      return false;
    }

    const stallAgeMs = Math.max(
      0,
      senderFrameReadyAtMs - (lastCaptureTsAdvancedAtMs ?? senderFrameReadyAtMs),
    );
    const stallThresholdMs = lowLatencyModeEnabled
      ? LOW_LATENCY_CAPTURE_STALL_THRESHOLD_MS
      : DEFAULT_CAPTURE_STALL_THRESHOLD_MS;
    if (!captureStallActive && stallAgeMs < stallThresholdMs) {
      return false;
    }

    const resetReason =
      typeof lastGainChangeAtMs === "number" &&
      senderFrameReadyAtMs - lastGainChangeAtMs <= GAIN_CHANGE_STALL_WINDOW_MS
        ? "gain_change"
        : "capture_stall";
    if (!captureStallActive) {
      captureStallActive = true;
      captureStallDetectedAtMs = senderFrameReadyAtMs;
      captureStallCount += 1;
      console.warn(
        `[sender-latency] JETSON CAPTURE STALL detected preview_frame_id=${
          previewFrameId ?? "-"
        } capture_ts_ms=${captureTsMs} stall_ms=${stallAgeMs} reason=${resetReason}`,
      );
      resetPreviewBacklog({
        reason: resetReason,
        previewFrameId,
        captureTsMs,
      });
    }
    return true;
  };

  const annotateStereoFrameEnvelopeLatency = (envelope, timingFields = {}) => {
    if (!envelope || envelope.messageType !== "stereo_frame") {
      return envelope;
    }

    const payload = envelope.payload;
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      return envelope;
    }

    const existingExtras =
      payload.extras && typeof payload.extras === "object" && !Array.isArray(payload.extras)
        ? payload.extras
        : {};
    const nextExtras = {
      ...existingExtras,
    };
    const assignTimingField = (camelKey, snakeKey, value) => {
      if (typeof value !== "number" || !Number.isFinite(value)) {
        return;
      }
      payload[camelKey] = value;
      payload[snakeKey] = value;
      nextExtras[camelKey] = value;
      nextExtras[snakeKey] = value;
    };

    assignTimingField("captureTsMs", "capture_ts_ms", timingFields.captureTsMs);
    assignTimingField(
      "encodeStartTsMs",
      "encode_start_ts_ms",
      timingFields.encodeStartTsMs,
    );
    assignTimingField(
      "encodeEndTsMs",
      "encode_end_ts_ms",
      timingFields.encodeEndTsMs,
    );
    assignTimingField("publishTsMs", "publish_ts_ms", timingFields.publishTsMs);
    payload.extras = nextExtras;
    return envelope;
  };

  const maybeLogJetsonFrameTiming = ({
    frameId: timingFrameId,
    previewFrameId,
    latestGeneratedPreviewFrameId,
    captureTsMs,
    encodeStartTsMs,
    encodeEndTsMs,
    publishTsMs,
    dropped = false,
    dropReason,
  }) => {
    if (
      typeof captureTsMs !== "number" ||
      !Number.isFinite(captureTsMs) ||
      typeof encodeStartTsMs !== "number" ||
      !Number.isFinite(encodeStartTsMs) ||
      typeof encodeEndTsMs !== "number" ||
      !Number.isFinite(encodeEndTsMs) ||
      typeof publishTsMs !== "number" ||
      !Number.isFinite(publishTsMs)
    ) {
      return;
    }

    const captureToEncode = Math.max(0, encodeStartTsMs - captureTsMs);
    const encodeTime = Math.max(0, encodeEndTsMs - encodeStartTsMs);
    const encodeToPublish = Math.max(0, publishTsMs - encodeEndTsMs);
    const totalPreNetwork = Math.max(0, publishTsMs - captureTsMs);
    if (totalPreNetwork > JETSON_FRAME_TIMING_MAX_REASONABLE_MS) {
      return;
    }
    if (totalPreNetwork > JETSON_BACKLOG_SEVERE_THRESHOLD_MS) {
      backlogSevereCount += 1;
      console.warn(
        `[sender-latency] JETSON BACKLOG SEVERE frameId=${timingFrameId ?? "-"} preview_frame_id=${
          previewFrameId ?? "-"
        } total_pre_network=${totalPreNetwork}ms latest_preview_frame_id=${
          latestGeneratedPreviewFrameId ?? "-"
        } severe_count=${backlogSevereCount}`,
      );
    } else if (totalPreNetwork > JETSON_BACKLOG_DETECTED_THRESHOLD_MS) {
      backlogDetectedCount += 1;
      console.warn(
        `[sender-latency] JETSON BACKLOG DETECTED frameId=${timingFrameId ?? "-"} preview_frame_id=${
          previewFrameId ?? "-"
        } total_pre_network=${totalPreNetwork}ms latest_preview_frame_id=${
          latestGeneratedPreviewFrameId ?? "-"
        } detected_count=${backlogDetectedCount}`,
      );
    }

    if (
      !dropped &&
      typeof lastFrameTimingLogAtMs === "number" &&
      publishTsMs - lastFrameTimingLogAtMs < JETSON_FRAME_TIMING_LOG_INTERVAL_MS &&
      totalPreNetwork <= JETSON_BACKLOG_DETECTED_THRESHOLD_MS
    ) {
      return;
    }

    lastFrameTimingLogAtMs = publishTsMs;
    console.log(
      `[sender-latency] JETSON FRAME TIMING frameId=${timingFrameId ?? "-"} preview_frame_id=${
        previewFrameId ?? "-"
      } capture_to_encode=${captureToEncode}ms encode_time=${encodeTime}ms encode_to_publish=${encodeToPublish}ms total_pre_network=${totalPreNetwork}ms latest_preview_frame_id=${
        latestGeneratedPreviewFrameId ?? "-"
      } dropped=${dropped ? dropReason ?? "yes" : "no"}`,
    );
  };

  const logJetsonLatencySummary = () => {
    console.log(
      `[sender-latency] summary for ${remoteLabel}: dropped_before_encode=${supersededBeforeEncodeDropCount} dropped_during_encode=${supersededDuringEncodeDropCount} dropped_pre_publish=${prePublishDropCount} backlog_detected=${backlogDetectedCount} backlog_severe=${backlogSevereCount} capture_stall_count=${captureStallCount}`,
    );
  };

  const logSupersededFrameDrop = ({
    reason,
    frameId: droppedFrameId,
    previewFrameId,
    latestGeneratedPreviewFrameId,
    captureTsMs,
    encodeStartTsMs,
    encodeEndTsMs,
    publishTsMs,
  }) => {
    if (reason === "superseded_before_encode") {
      supersededBeforeEncodeDropCount += 1;
    } else if (reason === "superseded_during_encode") {
      supersededDuringEncodeDropCount += 1;
    } else {
      prePublishDropCount += 1;
    }
    const totalDrops =
      supersededBeforeEncodeDropCount +
      supersededDuringEncodeDropCount +
      prePublishDropCount;
    console.warn(
      `[sender-latency] JETSON FRAME DROP ${reason} frameId=${droppedFrameId ?? "-"} preview_frame_id=${
        previewFrameId ?? "-"
      } latest_preview_frame_id=${latestGeneratedPreviewFrameId ?? "-"} total_drops=${totalDrops}`,
    );
    maybeLogJetsonFrameTiming({
      frameId: droppedFrameId,
      previewFrameId,
      latestGeneratedPreviewFrameId,
      captureTsMs,
      encodeStartTsMs,
      encodeEndTsMs,
      publishTsMs,
      dropped: true,
      dropReason: reason,
    });
  };

  const logSocketBinaryDebug = (label, fields = []) => {
    console.log(
      `[sender-binary-debug] ${label} for ${remoteLabel}: ${fields.join(" ")}`.trim(),
    );
  };

  const recordProviderReadyDebug = (providerStatus) => {
    logSocketBinaryDebug("provider ready", [
      `after=${resolveConnectionElapsedMs()}ms`,
      `source_state=${resolveSourceState(providerStatus)}`,
      `capture_health=${providerStatus.captureHealthState ?? "-"}`,
      `status="${truncateSocketDebugText(providerStatus.detailText)}"`,
    ]);
  };

  const resolveConfiguredLivePathSource = (providerStatus) => {
    if (config.provider === "camera" && config.captureBackend === "jetson") {
      if (!config.jetsonPreviewEnabled) {
        return "control_plane";
      }
      return providerStatus?.previewFallbackActive ? "fallback" : "real_live";
    }
    if (providerStatus?.replayFrameCount || config.provider === "replay") {
      return "replay";
    }
    if (config.provider === "camera") {
      return "snapshot";
    }
    return "fallback";
  };

  const logLivePathDebug = (providerStatus) => {
    console.log(
      `[sender-live-path] JETSON LIVE PATH backend=${config.captureBackend} frame_provider=${
        frameProvider?.constructor?.name ?? "unknown"
      } image_mode=${config.imageMode} low_latency_mode=${
        lowLatencyModeEnabled ? "enabled" : "disabled"
      } single_eye_mode=${singleEyeMode ?? "off"} source=${resolveConfiguredLivePathSource(
        providerStatus,
      )} capture_transport=${providerStatus?.previewCaptureTransport ?? "-"} fallback_active=${
        providerStatus?.previewFallbackActive === true ? "yes" : "no"
      } require_appsink_live=${requireAppsinkLive ? "enabled" : "disabled"} require_fresh_frames=${
        requireFreshFrames || providerStatus?.previewRequireFreshFrames === true
          ? "enabled"
          : "disabled"
      } preview_output=${providerStatus?.previewOutputWidth ?? "-"}x${
        providerStatus?.previewOutputHeight ?? "-"
      } jpeg_quality=${providerStatus?.previewJpegQuality ?? "-"} profile=${
        providerStatus?.runtimeProfileName ?? config.jetsonRuntimeProfile ?? "-"
      }`,
    );
  };

  const recordJsonSendSuccess = (envelope, byteSize) => {
    const completedAtMs = Date.now();
    const messageType =
      typeof envelope?.messageType === "string" && envelope.messageType.length > 0
        ? envelope.messageType
        : "unknown";
    socketBinaryDebug.jsonSendSuccessCount += 1;
    socketBinaryDebug.lastJsonSendSuccessAtMs = completedAtMs;
    socketBinaryDebug.lastJsonSendSuccessType = messageType;
    if (socketBinaryDebug.firstJsonSendSuccessAtMs !== undefined) {
      return;
    }

    socketBinaryDebug.firstJsonSendSuccessAtMs = completedAtMs;
    socketBinaryDebug.firstJsonSendSuccessType = messageType;
    socketBinaryDebug.firstJsonSendSuccessBytes = byteSize;
    logSocketBinaryDebug("first json send success", [
      `after=${resolveConnectionElapsedMs(completedAtMs)}ms`,
      `message_type=${messageType}`,
      `bytes=${byteSize}`,
      `buffered_amount=${socket.bufferedAmount ?? 0}`,
    ]);
  };

  const recordJsonSendError = (error, envelope, byteSize) => {
    socketBinaryDebug.jsonSendErrorCount += 1;
    if (socketBinaryDebug.jsonSendErrorCount !== 1) {
      return;
    }

    const errorCode =
      error && typeof error === "object" && typeof error.code === "string"
        ? error.code
        : "-";
    const errorMessage =
      error instanceof Error ? truncateSocketDebugText(error.message) : truncateSocketDebugText(String(error));
    const messageType =
      typeof envelope?.messageType === "string" && envelope.messageType.length > 0
        ? envelope.messageType
        : "unknown";
    logSocketBinaryDebug("first json send error", [
      `after=${resolveConnectionElapsedMs()}ms`,
      `message_type=${messageType}`,
      `bytes=${byteSize}`,
      `code=${errorCode}`,
      `message="${errorMessage}"`,
      `binary_send_successes=${socketBinaryDebug.binarySendSuccessCount}`,
    ]);
  };

  const recordBinarySendAttempt = (envelope, providerFrame, byteSize) => {
    const attemptedAtMs = Date.now();
    const framePayload = envelope?.payload ?? {};
    const extras = framePayload?.extras ?? {};
    const attempt = {
      attemptedAtMs,
      frameId:
        typeof framePayload.frameId === "number" && Number.isFinite(framePayload.frameId)
          ? framePayload.frameId
          : undefined,
      previewFrameId:
        typeof extras.previewFrameId === "number" && Number.isFinite(extras.previewFrameId)
          ? extras.previewFrameId
          : undefined,
      byteSize,
      leftByteSize: resolveBinaryByteLength(providerFrame?.left?.bytes),
      rightByteSize: resolveBinaryByteLength(providerFrame?.right?.bytes),
      bufferedAmount: socket.bufferedAmount ?? 0,
      oversize:
        config.maxRecommendedPayloadBytes > 0 &&
        byteSize > config.maxRecommendedPayloadBytes,
    };
    socketBinaryDebug.binarySendAttemptCount += 1;
    if (socketBinaryDebug.firstBinarySendAttemptAtMs === undefined) {
      socketBinaryDebug.firstBinarySendAttemptAtMs = attemptedAtMs;
      socketBinaryDebug.firstBinarySendAttemptFrameId = attempt.frameId;
      socketBinaryDebug.firstBinarySendAttemptPreviewFrameId = attempt.previewFrameId;
      socketBinaryDebug.firstBinarySendAttemptBytes = byteSize;
    }
    if (socketBinaryDebug.binarySendAttemptCount <= SOCKET_BINARY_DEBUG_SAMPLE_LIMIT) {
      logSocketBinaryDebug(
        `binary send attempt #${socketBinaryDebug.binarySendAttemptCount}`,
        [
          `after=${resolveConnectionElapsedMs(attemptedAtMs)}ms`,
          `frame_id=${attempt.frameId ?? "-"}`,
          `preview_frame_id=${attempt.previewFrameId ?? "-"}`,
          `bytes=${attempt.byteSize}`,
          `left_bytes=${attempt.leftByteSize}`,
          `right_bytes=${attempt.rightByteSize}`,
          `buffered_amount=${attempt.bufferedAmount}`,
          `oversize=${attempt.oversize ? "yes" : "no"}`,
        ],
      );
    }
    return attempt;
  };

  const recordBinarySendSuccess = (attempt) => {
    const completedAtMs = Date.now();
    socketBinaryDebug.binarySendSuccessCount += 1;
    if (socketBinaryDebug.firstBinarySendSuccessAtMs !== undefined) {
      return;
    }

    socketBinaryDebug.firstBinarySendSuccessAtMs = completedAtMs;
    socketBinaryDebug.firstBinarySendSuccessFrameId = attempt.frameId;
    socketBinaryDebug.firstBinarySendSuccessPreviewFrameId = attempt.previewFrameId;
    socketBinaryDebug.firstBinarySendSuccessBytes = attempt.byteSize;
    logSocketBinaryDebug("first binary send success", [
      `after=${resolveConnectionElapsedMs(completedAtMs)}ms`,
      `frame_id=${attempt.frameId ?? "-"}`,
      `preview_frame_id=${attempt.previewFrameId ?? "-"}`,
      `bytes=${attempt.byteSize}`,
      `callback_delay_ms=${Math.max(0, completedAtMs - attempt.attemptedAtMs)}`,
      `json_send_successes=${socketBinaryDebug.jsonSendSuccessCount}`,
      `buffered_amount=${socket.bufferedAmount ?? 0}`,
    ]);
  };

  const recordBinarySendError = (error, attempt) => {
    const errorAtMs = Date.now();
    const errorCode =
      error && typeof error === "object" && typeof error.code === "string"
        ? error.code
        : "-";
    const errorMessage =
      error instanceof Error ? truncateSocketDebugText(error.message) : truncateSocketDebugText(String(error));
    socketBinaryDebug.binarySendErrorCount += 1;
    if (socketBinaryDebug.firstBinarySendErrorAtMs !== undefined) {
      return;
    }

    socketBinaryDebug.firstBinarySendErrorAtMs = errorAtMs;
    socketBinaryDebug.firstBinarySendErrorFrameId = attempt.frameId;
    socketBinaryDebug.firstBinarySendErrorPreviewFrameId = attempt.previewFrameId;
    socketBinaryDebug.firstBinarySendErrorBytes = attempt.byteSize;
    socketBinaryDebug.firstBinarySendErrorCode = errorCode;
    socketBinaryDebug.firstBinarySendErrorMessage = errorMessage;
    logSocketBinaryDebug("first binary send error", [
      `after=${resolveConnectionElapsedMs(errorAtMs)}ms`,
      `frame_id=${attempt.frameId ?? "-"}`,
      `preview_frame_id=${attempt.previewFrameId ?? "-"}`,
      `bytes=${attempt.byteSize}`,
      `code=${errorCode}`,
      `message="${errorMessage}"`,
      `json_send_successes=${socketBinaryDebug.jsonSendSuccessCount}`,
      `binary_send_successes=${socketBinaryDebug.binarySendSuccessCount}`,
      `first_json_success_after=${
        typeof socketBinaryDebug.firstJsonSendSuccessAtMs === "number"
          ? `${resolveConnectionElapsedMs(socketBinaryDebug.firstJsonSendSuccessAtMs)}ms`
          : "-"
      }`,
      `last_json_type=${socketBinaryDebug.lastJsonSendSuccessType ?? "-"}`,
      `last_json_success_after=${
        typeof socketBinaryDebug.lastJsonSendSuccessAtMs === "number"
          ? `${resolveConnectionElapsedMs(socketBinaryDebug.lastJsonSendSuccessAtMs)}ms`
          : "-"
      }`,
      `buffered_amount=${socket.bufferedAmount ?? 0}`,
    ]);
  };

  const recordSocketCloseDebug = (code, reason) => {
    const closedAtMs = Date.now();
    if (socketBinaryDebug.closeObservedAtMs !== undefined) {
      return;
    }

    socketBinaryDebug.closeObservedAtMs = closedAtMs;
    socketBinaryDebug.closeCode =
      typeof code === "number" && Number.isFinite(code) ? code : undefined;
    socketBinaryDebug.closeReason = resolveSocketCloseReasonText(reason);
    logSocketBinaryDebug("socket close", [
      `after=${resolveConnectionElapsedMs(closedAtMs)}ms`,
      `code=${socketBinaryDebug.closeCode ?? "-"}`,
      `reason="${socketBinaryDebug.closeReason}"`,
      `json_send_successes=${socketBinaryDebug.jsonSendSuccessCount}`,
      `binary_send_attempts=${socketBinaryDebug.binarySendAttemptCount}`,
      `binary_send_successes=${socketBinaryDebug.binarySendSuccessCount}`,
      `binary_send_errors=${socketBinaryDebug.binarySendErrorCount}`,
      `first_binary_success_after=${
        typeof socketBinaryDebug.firstBinarySendSuccessAtMs === "number"
          ? `${resolveConnectionElapsedMs(socketBinaryDebug.firstBinarySendSuccessAtMs)}ms`
          : "-"
      }`,
      `first_binary_error_after=${
        typeof socketBinaryDebug.firstBinarySendErrorAtMs === "number"
          ? `${resolveConnectionElapsedMs(socketBinaryDebug.firstBinarySendErrorAtMs)}ms`
          : "-"
      }`,
    ]);
  };

  const recordSocketErrorDebug = (error) => {
    const errorAtMs = Date.now();
    if (socketBinaryDebug.firstSocketErrorAtMs !== undefined) {
      return;
    }

    socketBinaryDebug.firstSocketErrorAtMs = errorAtMs;
    socketBinaryDebug.firstSocketErrorCode =
      error && typeof error === "object" && typeof error.code === "string"
        ? error.code
        : "-";
    socketBinaryDebug.firstSocketErrorMessage =
      error instanceof Error ? truncateSocketDebugText(error.message) : truncateSocketDebugText(String(error));
    logSocketBinaryDebug("socket error", [
      `after=${resolveConnectionElapsedMs(errorAtMs)}ms`,
      `code=${socketBinaryDebug.firstSocketErrorCode}`,
      `message="${socketBinaryDebug.firstSocketErrorMessage}"`,
      `binary_send_successes=${socketBinaryDebug.binarySendSuccessCount}`,
      `binary_send_errors=${socketBinaryDebug.binarySendErrorCount}`,
    ]);
  };

  console.log(`[sender-prototype] client connected from ${remoteLabel}`);
  logSocketBinaryDebug("socket open", [
    "after=0ms",
    `opened_at=${new Date(connectionStartedAtMs).toISOString()}`,
  ]);

  const releasePreviewOwnership = (reason) => {
    if (!previewOwnerClaimed) {
      return;
    }

    releasePreviewOwnershipForConnection({
      connectionId,
      remoteLabel,
      previewOwnershipState,
      reason,
    });
    previewOwnerClaimed = false;
  };

  const handleSocketSendFailure = (error, transportLabel) => {
    console.error(`[sender-prototype] ${transportLabel} for ${remoteLabel}:`, error);
    if (clientShuttingDown || !isFatalSocketSendError(error)) {
      return;
    }

    console.warn(
      `[sender-prototype] fatal ${transportLabel} for ${remoteLabel}; shutting down connection.`,
    );
    void shutdownClientConnection({
      reason: "socket_send_error",
      terminateSocket: true,
    });
  };

  const warnIfPayloadOversize = (byteSize) => {
    if (
      warnedOversize ||
      config.maxRecommendedPayloadBytes <= 0 ||
      byteSize <= config.maxRecommendedPayloadBytes
    ) {
      return;
    }

    warnedOversize = true;
    console.warn(
      `[sender-prototype] warning: message size ${byteSize} bytes exceeds recommended ${config.maxRecommendedPayloadBytes} bytes.`,
    );
  };

  const sendEnvelope = (envelope) => {
    if (socket.readyState !== WebSocket.OPEN) {
      return;
    }

    annotateStereoFrameEnvelopeSendAt(envelope);
    const serializedEnvelope = JSON.stringify(envelope);
    const byteSize = Buffer.byteLength(serializedEnvelope, "utf8");
    warnIfPayloadOversize(byteSize);
    socket.send(serializedEnvelope, (error) => {
      if (error) {
        recordJsonSendError(error, envelope, byteSize);
        handleSocketSendFailure(error, "socket send error");
        return;
      }
      recordJsonSendSuccess(envelope, byteSize);
    });
  };

  const sendBinaryStereoFrameEnvelope = (envelope, providerFrame, options = {}) => {
    if (socket.readyState !== WebSocket.OPEN) {
      return { sent: false, dropped: false };
    }

    const previewFrameId =
      typeof options.previewFrameId === "number" && Number.isFinite(options.previewFrameId)
        ? options.previewFrameId
        : undefined;
    const captureTsMs = resolveFiniteNumberMetadata(
      options.captureTsMs,
      resolveProviderCaptureTsMs(providerFrame),
    );
    const encodeStartTsMs = Date.now();
    annotateStereoFrameEnvelopeSendAt(envelope);
    const binaryMessage = encodeBinaryStereoFrameMessage({
      envelope,
      leftImageBytes: providerFrame.left.bytes,
      rightImageBytes: providerFrame.right.bytes,
    });
    const encodeEndTsMs = Date.now();
    const latestGeneratedPreviewFrameIdAfterEncode =
      resolveLatestGeneratedPreviewFrameId();
    if (
      typeof previewFrameId === "number" &&
      typeof latestGeneratedPreviewFrameIdAfterEncode === "number" &&
      previewFrameId < latestGeneratedPreviewFrameIdAfterEncode
    ) {
      logSupersededFrameDrop({
        reason: "superseded_during_encode",
        frameId: options.frameId,
        previewFrameId,
        latestGeneratedPreviewFrameId:
          latestGeneratedPreviewFrameIdAfterEncode,
        captureTsMs,
        encodeStartTsMs,
        encodeEndTsMs,
        publishTsMs: encodeEndTsMs,
      });
      return { sent: false, dropped: true, reason: "superseded_during_encode" };
    }
    const publishAttemptTsMs = Date.now();
    const latestGeneratedPreviewFrameIdBeforePublish =
      resolveLatestGeneratedPreviewFrameId();
    if (
      typeof previewFrameId === "number" &&
      typeof latestGeneratedPreviewFrameIdBeforePublish === "number" &&
      previewFrameId < latestGeneratedPreviewFrameIdBeforePublish
    ) {
      logSupersededFrameDrop({
        reason: "superseded_pre_publish",
        frameId: options.frameId,
        previewFrameId,
        latestGeneratedPreviewFrameId:
          latestGeneratedPreviewFrameIdBeforePublish,
        captureTsMs,
        encodeStartTsMs,
        encodeEndTsMs,
        publishTsMs: publishAttemptTsMs,
      });
      return { sent: false, dropped: true, reason: "superseded_pre_publish" };
    }
    maybeLogJetsonFrameTiming({
      frameId: options.frameId,
      previewFrameId,
      latestGeneratedPreviewFrameId: latestGeneratedPreviewFrameIdBeforePublish,
      captureTsMs,
      encodeStartTsMs,
      encodeEndTsMs,
      publishTsMs: publishAttemptTsMs,
    });
    const binarySendAttempt = recordBinarySendAttempt(
      envelope,
      providerFrame,
      binaryMessage.byteLength,
    );
    const bufferedAmount = socket.bufferedAmount ?? 0;
    const maxBufferedBytes = Math.max(
      config.maxRecommendedPayloadBytes,
      binaryMessage.byteLength,
    );
    if (lowLatencyModeEnabled && bufferedAmount > maxBufferedBytes) {
      logSupersededFrameDrop({
        reason: "superseded_pre_publish",
        frameId: options.frameId,
        previewFrameId,
        latestGeneratedPreviewFrameId: latestGeneratedPreviewFrameIdBeforePublish,
        captureTsMs,
        encodeStartTsMs,
        encodeEndTsMs,
        publishTsMs: publishAttemptTsMs,
      });
      return {
        sent: false,
        dropped: true,
        reason: "superseded_pre_publish",
      };
    }
    warnIfPayloadOversize(binaryMessage.byteLength);
    socket.send(
      binaryMessage,
      {
        binary: true,
      },
      (error) => {
        if (error) {
          recordBinarySendError(error, binarySendAttempt);
          handleSocketSendFailure(error, "binary send error");
          return;
        }
        recordBinarySendSuccess(binarySendAttempt);
      },
    );
    return {
      sent: true,
      dropped: false,
      encodeStartTsMs,
      encodeEndTsMs,
      publishTsMs: publishAttemptTsMs,
    };
  };

  const nextSequence = () => {
    sequence += 1;
    return sequence;
  };

  const clearScheduledFrame = () => {
    clearTimeout(frameTimer);
    frameTimer = undefined;
  };

  const isClientConnectionActive = () => {
    return !clientShuttingDown && socket.readyState === WebSocket.OPEN;
  };

  const emitShutdownLog = (error) => {
    if (shutdownLogEmitted) {
      return;
    }

    shutdownLogEmitted = true;
    logJetsonLatencySummary();
    if (error) {
      console.error(`[sender-prototype] socket error for ${remoteLabel}:`, error);
      return;
    }

    console.log(`[sender-prototype] client disconnected from ${remoteLabel}`);
  };

  const stopClientResources = async () => {
    if (previewRuntimeSession) {
      if (
        !shouldStopWarmPreviewSessionForConnection({
          previewOwnershipState,
          session: previewRuntimeSession,
          connectionId,
        })
      ) {
        return;
      }
      await stopWarmPreviewSession(previewRuntimeSession);
      return;
    }
    await frameProvider.stop().catch(() => {});
    await thermalFrameProvider?.stop().catch(() => {});
    await irIlluminatorController.stop().catch(() => {});
  };

  const cleanupAfterDisconnectedStartup = async () => {
    if (isClientConnectionActive()) {
      return false;
    }

    clearScheduledFrame();
    clearInterval(sourceStatusTimer);
    clearInterval(healthLogTimer);
    await stopClientResources();
    return true;
  };

  const shutdownClientConnection = async (options = {}) => {
    const {
      reason = "connection_closed",
      terminateSocket = false,
    } = options;
    if (shutdownPromise) {
      await shutdownPromise;
      if (terminateSocket && socket.readyState !== WebSocket.CLOSED) {
        try {
          socket.terminate();
        } catch {}
      }
      return;
    }

    clientShuttingDown = true;
    clearScheduledFrame();
    clearInterval(sourceStatusTimer);
    clearInterval(healthLogTimer);
    shutdownPromise = (async () => {
      const preservedWarmSession = preserveWarmPreviewSession({
        previewOwnershipState,
        session: previewRuntimeSession,
        remoteAddress,
        remoteLabel,
        reason,
      });
      if (preservedWarmSession) {
        releasePreviewOwnership(reason);
        return;
      }

      await stopClientResources();
      releasePreviewOwnership(reason);
    })();
    try {
      await shutdownPromise;
    } finally {
      activeConnectionShutdowns?.delete(shutdownClientConnection);
    }
    if (terminateSocket && socket.readyState !== WebSocket.CLOSED) {
      try {
        socket.terminate();
      } catch {}
    }
  };

  activeConnectionShutdowns?.add(shutdownClientConnection);
  if (previewOwnerClaimed) {
    setPreviewOwnerShutdownConnection({
      connectionId,
      previewOwnershipState,
      shutdownConnection: shutdownClientConnection,
    });
  }

  socket.on("close", async (code, reason) => {
    recordSocketCloseDebug(code, reason);
    await shutdownClientConnection({
      reason: "connection_closed",
    });
    emitShutdownLog();
  });

  socket.on("error", async (error) => {
    recordSocketErrorDebug(error);
    await shutdownClientConnection({
      reason: "socket_error",
      terminateSocket: true,
    });
    emitShutdownLog(error);
  });

  const sendSourceStatus = (overrides = {}, timestampMs = Date.now()) => {
    if (
      shouldDropHeartbeat({
        enabled: Boolean(config.faultInjectHeartbeatDrop),
        connectionStartedAtMs,
        nowMs: timestampMs,
        dropAfterMs: config.faultInjectHeartbeatDropAfterMs,
      })
    ) {
      if (!heartbeatDropLogged) {
        heartbeatDropLogged = true;
        console.warn(
          `[sender-health-event] client=${remoteLabel} event=heartbeat_drop after=${config.faultInjectHeartbeatDropAfterMs}ms`,
        );
      }
      return;
    }

    const providerStatus = frameProvider.getStatus();
    const thermalProviderStatus = thermalFrameProvider?.getStatus();
    const irIlluminatorStatus = irIlluminatorController.getStatus();
    maybeLogHealthTransition(providerStatus, config, remoteLabel, {
      lastHealthTransitionKey,
      setLastHealthTransitionKey: (value) => {
        lastHealthTransitionKey = value;
      },
    });
    sendEnvelope(
      buildSourceStatusEnvelope(
        {
          sourceState: resolveSourceState(providerStatus),
          lastFrameId:
            typeof overrides.lastFrameId === "number"
              ? overrides.lastFrameId
              : providerStatus.lastFrameIndex,
          lastTimestampMs:
            typeof overrides.lastTimestampMs === "number"
              ? overrides.lastTimestampMs
              : providerStatus.lastCaptureTimestampMs ??
                providerStatus.lastFrameTimestampMs,
          lastError:
            overrides.lastError !== undefined
              ? overrides.lastError
              : providerStatus.lastCaptureError ?? providerStatus.lastError,
          statusText:
            overrides.statusText !== undefined
              ? overrides.statusText
              : providerStatus.detailText,
          telemetryUpdatedAtMs: providerStatus.telemetryUpdatedAtMs,
          cameraTelemetry: createSourceStatusCameraTelemetry(providerStatus),
          thermalTelemetry: createSourceStatusThermalTelemetry(
            thermalProviderStatus,
          ),
          irIlluminatorStatus: createSourceStatusIrIlluminatorStatus(
            irIlluminatorStatus,
          ),
        },
        {
          timestampMs,
          sequence: nextSequence(),
        },
      ),
    );
  };

  const sendTransportStatus = (overrides = {}, timestampMs = Date.now()) => {
    sendEnvelope(
      buildTransportStatusEnvelope(
        {
          transportState: "running",
          connected: true,
          ...overrides,
        },
        {
          timestampMs,
          sequence: nextSequence(),
        },
      ),
    );
  };

  const sendProviderError = (error, messagePrefix) => {
    const message = `${messagePrefix}${error instanceof Error ? error.message : String(error)}`;
    sendEnvelope(
      buildErrorEnvelope(
        {
          code: "source_provider_error",
          stage: "source",
          recoverable: false,
          message,
        },
        {
          sequence: nextSequence(),
        },
      ),
    );
    sendSourceStatus(
      {
        lastError: message,
      },
      Date.now(),
    );
  };

  const sendStereoFrame = async () => {
    if (!isClientConnectionActive()) {
      return undefined;
    }

    try {
      const providerFrame = await frameProvider.getNextStereoFrame();
      if (!isClientConnectionActive()) {
        return undefined;
      }
      const thermalFrame = await captureThermalFrameSafely({
        thermalFrameProvider,
        remoteLabel,
      });
      if (!isClientConnectionActive()) {
        return undefined;
      }
      const senderFrameReadyAtMs = Date.now();
      const captureTsMs = resolveProviderCaptureTsMs(providerFrame);
      senderObservedSendFps = updateObservedFpsEstimate({
        previousEstimate: senderObservedSendFps,
        previousTimestampMs: lastSenderFrameReadyAtMs,
        currentTimestampMs: senderFrameReadyAtMs,
      });
      lastSenderFrameReadyAtMs = senderFrameReadyAtMs;
      const previewFrameId =
        typeof providerFrame?.extras?.previewFrameId === "number" &&
        Number.isFinite(providerFrame.extras.previewFrameId)
          ? providerFrame.extras.previewFrameId
          : undefined;
      const previewFrameIdDeltaFromPreviousSend =
        typeof previewFrameId === "number" &&
        typeof lastPreviewFrameIdSent === "number" &&
        Number.isFinite(lastPreviewFrameIdSent)
          ? previewFrameId - lastPreviewFrameIdSent
          : undefined;
      const previewFrameGapFromPreviousSend =
        typeof previewFrameIdDeltaFromPreviousSend === "number" &&
        Number.isFinite(previewFrameIdDeltaFromPreviousSend)
          ? Math.max(0, previewFrameIdDeltaFromPreviousSend - 1)
          : undefined;
      if (
        maybeHandleCaptureStall({
          previewFrameId,
          captureTsMs,
          senderFrameReadyAtMs,
        })
      ) {
        return null;
      }
      const outputProviderFrame = applySingleEyeModeToProviderFrame(providerFrame);
      const latestGeneratedPreviewFrameIdBeforeEncode =
        resolveLatestGeneratedPreviewFrameId();
      const tentativeFrameId = frameId + 1;
      if (
        typeof previewFrameId === "number" &&
        typeof latestGeneratedPreviewFrameIdBeforeEncode === "number" &&
        previewFrameId < latestGeneratedPreviewFrameIdBeforeEncode
      ) {
        logSupersededFrameDrop({
          reason: "superseded_before_encode",
          frameId: tentativeFrameId,
          previewFrameId,
          latestGeneratedPreviewFrameId: latestGeneratedPreviewFrameIdBeforeEncode,
          captureTsMs,
          encodeStartTsMs: senderFrameReadyAtMs,
          encodeEndTsMs: senderFrameReadyAtMs,
          publishTsMs: senderFrameReadyAtMs,
        });
        return null;
      }
      const stereoFrameEnvelope = buildStereoFrameEnvelope(
        createStereoFramePayload({
          config,
          frameId: tentativeFrameId,
          providerFrame: outputProviderFrame,
          thermalFrame,
          thermalStatus: thermalFrameProvider?.getStatus(),
          additionalExtras: {
            senderFrameReadyAtMs,
            senderObservedSendFps,
            previewFrameIdDeltaFromPreviousSend,
            previewFrameGapFromPreviousSend,
            lowLatencyMode: lowLatencyModeEnabled,
            ...(singleEyeMode ? { singleEyeMode } : {}),
          },
        }),
        {
          timestampMs: outputProviderFrame.timestampMs,
          sequence: nextSequence(),
        },
      );
      const senderEnvelopeBuiltAtMs = Date.now();
      annotateStereoFrameEnvelopeLatency(stereoFrameEnvelope, {
        captureTsMs,
        encodeStartTsMs: senderFrameReadyAtMs,
        encodeEndTsMs: senderEnvelopeBuiltAtMs,
        publishTsMs: senderEnvelopeBuiltAtMs,
      });
      const stereoFramePayload =
        stereoFrameEnvelope.payload &&
        typeof stereoFrameEnvelope.payload === "object" &&
        !Array.isArray(stereoFrameEnvelope.payload)
          ? stereoFrameEnvelope.payload
          : undefined;
      if (stereoFramePayload) {
        const existingExtras =
          stereoFramePayload.extras &&
          typeof stereoFramePayload.extras === "object" &&
          !Array.isArray(stereoFramePayload.extras)
            ? stereoFramePayload.extras
            : {};
        stereoFramePayload.extras = {
          ...existingExtras,
          senderFrameReadyAtMs,
          senderEnvelopeBuiltAtMs,
          senderObservedSendFps,
          previewFrameIdDeltaFromPreviousSend,
          previewFrameGapFromPreviousSend,
        };
      }
      const latestGeneratedPreviewFrameIdBeforePublish =
        resolveLatestGeneratedPreviewFrameId();
      if (
        typeof previewFrameId === "number" &&
        typeof latestGeneratedPreviewFrameIdBeforePublish === "number" &&
        previewFrameId < latestGeneratedPreviewFrameIdBeforePublish
      ) {
        logSupersededFrameDrop({
          reason: "superseded_pre_publish",
          frameId: tentativeFrameId,
          previewFrameId,
          latestGeneratedPreviewFrameId:
            latestGeneratedPreviewFrameIdBeforePublish,
          captureTsMs,
          encodeStartTsMs: senderFrameReadyAtMs,
          encodeEndTsMs: senderEnvelopeBuiltAtMs,
          publishTsMs: senderEnvelopeBuiltAtMs,
        });
        return null;
      }
      let sendResult;
      if (config.imageMode === "binary_frame") {
        sendResult = sendBinaryStereoFrameEnvelope(
          stereoFrameEnvelope,
          outputProviderFrame,
          {
            frameId: tentativeFrameId,
            previewFrameId,
            captureTsMs,
          },
        );
      } else {
        const publishAttemptTsMs = Date.now();
        maybeLogJetsonFrameTiming({
          frameId: tentativeFrameId,
          previewFrameId,
          latestGeneratedPreviewFrameId: latestGeneratedPreviewFrameIdBeforePublish,
          captureTsMs,
          encodeStartTsMs: senderFrameReadyAtMs,
          encodeEndTsMs: senderEnvelopeBuiltAtMs,
          publishTsMs: publishAttemptTsMs,
        });
        sendEnvelope(stereoFrameEnvelope);
        sendResult = { sent: true, dropped: false };
      }
      if (!sendResult?.sent) {
        return null;
      }
      if (typeof previewFrameId === "number") {
        lastPreviewFrameIdSent = previewFrameId;
      }
      frameId = tentativeFrameId;
      maybeSendPerFrameSourceStatus(frameId, outputProviderFrame);
      return outputProviderFrame;
    } catch (error) {
      clearScheduledFrame();
      if (clientShuttingDown) {
        return undefined;
      }
      console.error(
        `[sender-prototype] frame provider error for ${remoteLabel}:`,
        error,
      );
      sendProviderError(error, "Frame provider failed: ");
      return undefined;
    }
  };

  const scheduleNextFrame = (delayMs) => {
    if (!isClientConnectionActive()) {
      return;
    }

    clearScheduledFrame();
    frameTimer = setTimeout(() => {
      frameTimer = undefined;
      if (!isClientConnectionActive()) {
        return;
      }
      void sendStereoFrameLoop();
    }, Math.max(0, Math.round(delayMs)));
  };

  const sendStereoFrameLoop = async () => {
    if (!isClientConnectionActive()) {
      return;
    }

    const providerFrame = await sendStereoFrame();
    if (providerFrame === null) {
      scheduleNextFrame(0);
      return;
    }
    if (!providerFrame || !isClientConnectionActive()) {
      return;
    }

    scheduleNextFrame(resolveNextStereoFrameDelayMs(config, providerFrame, forcedMaxFps));
  };

  const logHealthSummary = () => {
    const providerStatus = frameProvider.getStatus();
    maybeLogHealthTransition(providerStatus, config, remoteLabel, {
      lastHealthTransitionKey,
      setLastHealthTransitionKey: (value) => {
        lastHealthTransitionKey = value;
      },
    });
    console.log(formatHealthLogLine(providerStatus, config, remoteLabel));
  };

  const sendCapabilitiesSnapshot = () => {
    const providerStatus = frameProvider.getStatus();
    const thermalStatus = thermalFrameProvider?.getStatus();
    const irStatus = irIlluminatorController.getStatus();
    sendEnvelope(
      buildCapabilitiesEnvelope(
        createJetsonCapabilitiesPayload({
          senderName: config.senderName,
          senderVersion: config.senderVersion,
          supportedImagePayloadModes: ["base64", "data_url", "binary_frame"],
          maxRecommendedPayloadBytes: config.maxRecommendedPayloadBytes,
          stereoFormatNote: describeStereoFormatNote(config, providerStatus),
          thermalAvailable: thermalStatus?.thermalAvailable ?? false,
          thermalBackendIdentity: thermalStatus?.thermalBackendIdentity,
          thermalFrameWidth: thermalStatus?.thermalFrameWidth,
          thermalFrameHeight: thermalStatus?.thermalFrameHeight,
          thermalFrameRate: thermalStatus?.thermalFrameRate,
          thermalOverlaySupported: thermalStatus?.thermalOverlaySupported ?? false,
          supportedThermalOverlayModes: thermalStatus?.supportedThermalOverlayModes,
          thermalHealthState: thermalStatus?.thermalHealthState ?? "unavailable",
          thermalErrorText: thermalStatus?.thermalErrorText,
          irAvailable: irStatus.irAvailable,
          irBackendIdentity: irStatus.irBackendIdentity,
          irEnabled: irStatus.irEnabled,
          irLevel: irStatus.irLevel,
          irMaxLevel: irStatus.irMaxLevel,
          irControlSupported: irStatus.irControlSupported,
          irFaultState: irStatus.irFaultState,
          irErrorText: irStatus.irErrorText,
        }),
        {
          sequence: nextSequence(),
        },
      ),
    );
  };

  const applyLiveControlChanges = async (changes = {}) => {
    let appliedLocalChanges = false;
    if (
      typeof changes.thermalOverlayMode === "string" &&
      thermalFrameProvider?.setOverlayMode
    ) {
      thermalFrameProvider.setOverlayMode(changes.thermalOverlayMode);
      config.thermalOverlayMode = changes.thermalOverlayMode;
      appliedLocalChanges = true;
    }

    if (typeof changes.irEnabled === "boolean") {
      if (changes.irEnabled) {
        await irIlluminatorController.enable();
      } else {
        await irIlluminatorController.disable();
      }
      config.irEnabled = changes.irEnabled;
      appliedLocalChanges = true;
    }

    if (typeof changes.irLevel === "number" && changes.irEnabled !== false) {
      await irIlluminatorController.setLevel(changes.irLevel);
      const nextIrStatus = irIlluminatorController.getStatus();
      config.irLevel = nextIrStatus.irLevel;
      config.irEnabled = nextIrStatus.irEnabled;
      appliedLocalChanges = true;
    } else if (typeof changes.irEnabled === "boolean") {
      const nextIrStatus = irIlluminatorController.getStatus();
      config.irLevel = nextIrStatus.irLevel;
      config.irEnabled = nextIrStatus.irEnabled;
    }

    if (appliedLocalChanges) {
      sendCapabilitiesSnapshot();
      sendSourceStatus(
        {
          statusText: "Operator control settings applied.",
        },
        Date.now(),
      );
    }

    return appliedLocalChanges;
  };

  const handleFrameProviderControlCommand = async (command) => {
    if (!supportsFrameProviderControlCommands(frameProvider)) {
      return { handled: false };
    }

    return frameProvider.handleControlCommand(command);
  };

  const summarizeJetsonControlCommand = (command) => {
    if (command?.type === "operator_control_command") {
      return `changes=${JSON.stringify(command.payload ?? {})}`;
    }
    if (command?.type === "operator_snapshot_command") {
      return "snapshot=true";
    }
    if (command?.type === "session_command") {
      return `action=${command.payload?.action ?? "-"}`;
    }
    if (command?.type === "settings_patch") {
      return `changes=${JSON.stringify(command.payload?.changes ?? {})}`;
    }
    return "-";
  };

  const noteLatencySensitiveControlChange = (command) => {
    if (command?.type !== "operator_control_command") {
      return;
    }
    const payload =
      command.payload && typeof command.payload === "object" ? command.payload : {};
    const controlChangeFields = Object.entries(payload)
      .filter(([, value]) => value !== undefined)
      .map(([key]) => key);
    if (controlChangeFields.length > 0) {
      console.log(
        `[sender-preview-freshness] JETSON CONTROL CHANGE detected fields=${controlChangeFields.join(",")}`,
      );
    }
    if (typeof payload.gain === "number" || typeof payload.brightness === "number") {
      lastGainChangeAtMs = Date.now();
      console.warn(
        `[sender-preview-freshness] JETSON PIPELINE RESET control_change fields=${controlChangeFields.join(",")}`,
      );
      resetPreviewBacklog({
        reason: "control_change",
        captureTsMs: lastCaptureTsMsSeen,
      });
    }
  };

  const forwardFrameProviderControlCommand = async (command) => {
    console.log(`JETSON WS CONTROL ROUTE ENTER command_type=${command.type}`);
    const providerResult = await handleFrameProviderControlCommand(command);
    console.log(
      `JETSON WS CONTROL ROUTE EXIT command_type=${command.type} handled=${
        providerResult.handled ? "yes" : "no"
      } status="${truncateSocketDebugText(providerResult.statusText ?? "-")}"`,
    );
    return providerResult;
  };

  const sendUnsupportedControlCommand = (commandLabel) => {
    const message = `Unsupported control command: ${commandLabel}.`;
    sendEnvelope(
      buildErrorEnvelope(
        {
          code: "unsupported_control_command",
          stage: "source",
          recoverable: true,
          message,
        },
        {
          sequence: nextSequence(),
        },
      ),
    );
    sendSourceStatus(
      {
        statusText: message,
      },
      Date.now(),
    );
  };

  const handleControlMessage = async (data, isBinary = false) => {
    const normalizedMessageData = normalizeSocketMessageData(data);
    const messageLength = Buffer.byteLength(normalizedMessageData, "utf8");
    console.log(
      `JETSON WS MESSAGE RECEIVED type=${isBinary ? "binary" : "text"} length=${messageLength}`,
    );
    console.log(
      `JETSON WS TEXT BODY ${truncateSocketDebugText(
        normalizedMessageData.slice(0, 200),
      )}`,
    );
    console.log(
      `JETSON CONTROL RAW RECEIVED type=${
        typeof data === "string" ? "string" : isBinary ? "binary" : "buffer"
      } length=${messageLength}`,
    );

    let parsedMessage;
    try {
      parsedMessage = JSON.parse(normalizedMessageData);
    } catch (error) {
      sendEnvelope(
        buildErrorEnvelope(
          {
            code: "invalid_control_command",
            stage: "parse",
            recoverable: true,
            message:
              error instanceof Error
                ? error.message
                : "Invalid control command JSON.",
          },
          {
            sequence: nextSequence(),
          },
        ),
      );
      return;
    }

    let command;
    try {
      command = parseSenderControlCommand(parsedMessage);
    } catch (error) {
      sendEnvelope(
        buildErrorEnvelope(
          {
            code: "invalid_control_command",
            stage: "parse",
            recoverable: true,
            message:
              error instanceof Error
                ? error.message
                : "Invalid outbound control command.",
          },
          {
            sequence: nextSequence(),
          },
        ),
      );
      return;
    }

    console.log(
      `JETSON CONTROL PARSED raw_type=${parsedMessage?.type ?? "-"} command_type=${command.type} ${summarizeJetsonControlCommand(
        command,
      )}`,
    );
    noteLatencySensitiveControlChange(command);

    switch (command.type) {
      case "settings_patch":
        if (Object.keys(command.payload.changes).length === 0) {
          return;
        }
        try {
          const appliedLocalChanges = await applyLiveControlChanges(
            command.payload.changes,
          );
          const providerResult = await handleFrameProviderControlCommand(command);
          if (providerResult.handled) {
            if (providerResult.refreshCapabilities) {
              sendCapabilitiesSnapshot();
            }
            sendSourceStatus(
              {
                statusText: providerResult.statusText,
                lastError: undefined,
              },
              Date.now(),
            );
          } else if (appliedLocalChanges) {
            sendSourceStatus(
              {
                statusText: "Applied local runtime settings.",
                lastError: undefined,
              },
              Date.now(),
            );
          }
        } catch (error) {
          sendEnvelope(
            buildErrorEnvelope(
              {
                code: "jetson_bridge_command_failed",
                stage: "source",
                recoverable: true,
                message:
                  error instanceof Error
                    ? error.message
                    : "Jetson bridge control command failed.",
              },
              {
                sequence: nextSequence(),
              },
            ),
          );
          sendSourceStatus(
            {
              lastError:
                error instanceof Error ? error.message : String(error),
            },
            Date.now(),
          );
        }
        break;
      case "operator_control_command":
        if (Object.keys(command.payload ?? {}).length === 0) {
          console.log(
            "JETSON WS CONTROL ROUTE EXIT command_type=operator_control_command handled=yes no_op=yes",
          );
          break;
        }
        try {
          const providerResult = await forwardFrameProviderControlCommand(command);
          if (providerResult.handled) {
            if (providerResult.refreshCapabilities) {
              sendCapabilitiesSnapshot();
            }
            sendSourceStatus(
              {
                statusText: providerResult.statusText,
                lastError: undefined,
              },
              Date.now(),
            );
            break;
          }
        } catch (error) {
          sendEnvelope(
            buildErrorEnvelope(
              {
                code: "jetson_bridge_command_failed",
                stage: "source",
                recoverable: true,
                message:
                  error instanceof Error
                    ? error.message
                    : "Jetson bridge control command failed.",
              },
              {
                sequence: nextSequence(),
              },
            ),
          );
          sendSourceStatus(
            {
              lastError:
                error instanceof Error ? error.message : String(error),
            },
            Date.now(),
          );
          break;
        }
        sendUnsupportedControlCommand(command.type);
        break;
      case "operator_snapshot_command":
        try {
          const providerResult = await forwardFrameProviderControlCommand(command);
          if (providerResult.handled) {
            if (providerResult.refreshCapabilities) {
              sendCapabilitiesSnapshot();
            }
            sendSourceStatus(
              {
                statusText: providerResult.statusText,
                lastError: undefined,
              },
              Date.now(),
            );
            break;
          }
        } catch (error) {
          sendEnvelope(
            buildErrorEnvelope(
              {
                code: "jetson_bridge_command_failed",
                stage: "source",
                recoverable: true,
                message:
                  error instanceof Error
                    ? error.message
                    : "Jetson bridge control command failed.",
              },
              {
                sequence: nextSequence(),
              },
            ),
          );
          sendSourceStatus(
            {
              lastError:
                error instanceof Error ? error.message : String(error),
            },
            Date.now(),
          );
          break;
        }
        sendUnsupportedControlCommand(command.type);
        break;
      case "brightness_command":
      case "overlay_command":
      case "viewer_command":
      case "diagnostics_command":
        sendUnsupportedControlCommand(command.type);
        break;
      case "session_command":
        try {
          const providerResult = await handleFrameProviderControlCommand(command);
          if (providerResult.handled) {
            if (providerResult.refreshCapabilities) {
              sendCapabilitiesSnapshot();
            }
            sendSourceStatus(
              {
                statusText: providerResult.statusText,
                lastError: undefined,
              },
              Date.now(),
            );
            break;
          }
        } catch (error) {
          sendEnvelope(
            buildErrorEnvelope(
              {
                code: "jetson_bridge_command_failed",
                stage: "source",
                recoverable: true,
                message:
                  error instanceof Error
                    ? error.message
                    : "Jetson bridge control command failed.",
              },
              {
                sequence: nextSequence(),
              },
            ),
          );
          sendSourceStatus(
            {
              lastError:
                error instanceof Error ? error.message : String(error),
            },
            Date.now(),
          );
          break;
        }
        sendUnsupportedControlCommand(
          `session_command:${command.payload?.action ?? "unknown"}`,
        );
        break;
    }
  };

  socket.on("message", (data, isBinary) => {
    void handleControlMessage(data, isBinary);
  });

  sendCapabilitiesSnapshot();
  sendTransportStatus({
    statusText: `Jetson WebSocket connected for ${config.senderName}; starting ${config.provider} provider.`,
  });

  try {
    if (!previewRuntimeSession?.reusableAfterStartup) {
      if (previewRuntimeSession) {
        await ensureWarmPreviewSessionReady({
          config,
          previewOwnershipState,
          session: previewRuntimeSession,
        });
      } else {
        await frameProvider.start();
        if (await cleanupAfterDisconnectedStartup()) {
          return;
        }
        await thermalFrameProvider?.start();
        if (await cleanupAfterDisconnectedStartup()) {
          return;
        }
        await irIlluminatorController.start();
        if (await cleanupAfterDisconnectedStartup()) {
          return;
        }
        await applyConfiguredOperatorSettings({
          config,
          thermalFrameProvider,
          irIlluminatorController,
        });
      }
      if (await cleanupAfterDisconnectedStartup()) {
        return;
      }
    }
    const providerStatus = frameProvider.getStatus();
    recordProviderReadyDebug(providerStatus);
    logLivePathDebug(providerStatus);
    console.log(
      `[sender-prototype] provider ready for ${remoteLabel}: ${providerStatus.providerDisplayName}${
        reusedWarmPreviewSession ? " (warm session reused)" : ""
      }`,
    );
    sourceStatusTimer = setInterval(() => {
      sendSourceStatus({}, Date.now());
    }, resolveSourceStatusHeartbeatIntervalMs(config));
    if (config.healthLog) {
      logHealthSummary();
      healthLogTimer = setInterval(() => {
        logHealthSummary();
      }, Math.max(250, Math.round(config.healthLogIntervalMs)));
    }
    sendSourceStatus({}, Date.now());
    if (shouldAutoSendFrames(frameProvider)) {
      const initialFrame = await sendStereoFrame();
      if (initialFrame === null) {
        scheduleNextFrame(0);
      }
      if (initialFrame) {
        sendTransportStatus({
          statusText:
            config.captureBackend === "jetson" && config.jetsonPreviewEnabled
              ? `Jetson WebSocket connected for ${config.senderName}; preview bridge active and stereo_frame delivery is live.`
              : `Jetson WebSocket connected for ${config.senderName}; stereo_frame delivery is live.`,
        });
        scheduleNextFrame(
          resolveNextStereoFrameDelayMs(config, initialFrame, forcedMaxFps),
        );
      }
    } else {
      sendTransportStatus({
        statusText: `Jetson WebSocket connected for ${config.senderName}; control-plane telemetry is active and continuous stereo_frame transport is disabled.`,
      });
      console.log(
        `[sender-prototype] provider ${providerStatus.providerDisplayName} is running in control-plane mode without automatic stereo_frame streaming.`,
      );
    }
  } catch (error) {
    releasePreviewOwnership("startup_failed");
    console.error(
      `[sender-prototype] provider startup error for ${remoteLabel}:`,
      error,
    );
    sendTransportStatus({
      statusText: `Jetson WebSocket connected for ${config.senderName}; source provider startup failed.`,
      lastError: error instanceof Error ? error.message : String(error),
    });
    sendProviderError(error, "Frame provider failed to start: ");
  }
}

function createStereoFramePayload(options) {
  const {
    config,
    frameId,
    providerFrame,
    thermalFrame,
    thermalStatus,
    additionalExtras,
  } = options;
  const mergedExtras = {
    fpsTarget: Number(config.fps.toFixed(2)),
    imageMode: config.imageMode,
    providerType: providerFrame.providerType,
    ...sanitizePrimitiveMetadataRecord(providerFrame.extras),
    ...sanitizePrimitiveMetadataRecord(additionalExtras),
  };

  return {
    frameId,
    timestampMs: providerFrame.timestampMs,
    sourceId: `${config.senderName}:${providerFrame.providerType}`,
    sceneId: `jetson_sender_${providerFrame.providerType}_scene`,
    streamName: config.streamName,
    tags: [
      "jetson",
      "sender-prototype",
      `provider:${providerFrame.providerType}`,
      ...(providerFrame.tags ?? []),
    ],
    ...createExplicitStereoFrameTimingFields(mergedExtras),
    extras: mergedExtras,
    overlay: {
      label:
        providerFrame.overlayLabel ??
        `Prototype Frame ${String(frameId).padStart(4, "0")}`,
      annotations: [
        {
          id: "prototype-crosshair",
          kind: "crosshair",
          normalizedX: 0.5,
          normalizedY: 0.5,
        },
        {
          id: "prototype-text",
          kind: "text",
          normalizedX: 0.16,
          normalizedY: 0.16,
          label: `${config.senderName} F${frameId}`,
        },
      ],
    },
    ...(thermalFrame ? { thermalFrame } : {}),
    ...(thermalStatus?.currentOverlayMode
      ? { thermalOverlayMode: thermalStatus.currentOverlayMode }
      : {}),
    left: createProtocolEyePayload(
      "left",
      providerFrame.left,
      frameId,
      config.streamName,
      config.imageMode,
    ),
    right: createProtocolEyePayload(
      "right",
      providerFrame.right,
      frameId,
      config.streamName,
      config.imageMode,
    ),
  };
}

function annotateStereoFrameEnvelopeSendAt(envelope) {
  if (!envelope || envelope.messageType !== "stereo_frame") {
    return envelope;
  }

  const payload = envelope.payload;
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    return envelope;
  }

  const existingExtras =
    payload.extras && typeof payload.extras === "object" && !Array.isArray(payload.extras)
      ? payload.extras
      : {};
  const senderSocketSendAtMs = Date.now();
  payload.senderSocketSendAtMs = senderSocketSendAtMs;
  payload.publishTsMs = senderSocketSendAtMs;
  payload.publish_ts_ms = senderSocketSendAtMs;
  payload.extras = {
    ...existingExtras,
    senderSocketSendAtMs,
    publishTsMs: senderSocketSendAtMs,
    publish_ts_ms: senderSocketSendAtMs,
  };
  return envelope;
}

function createPreviewOwnershipState() {
  return {
    nextConnectionId: 1,
    ownerConnectionId: undefined,
    ownerRemoteAddress: undefined,
    ownerRemoteLabel: undefined,
    ownerShutdownConnection: undefined,
    preservedWarmPreviewSession: undefined,
  };
}

function shouldManageWarmPreviewSession(options) {
  const { config, previewOwnerClaimed } = options;
  return (
    previewOwnerClaimed === true &&
    config.provider === "camera" &&
    config.captureBackend === "jetson" &&
    config.jetsonPreviewEnabled === true
  );
}

function createWarmPreviewSession(options) {
  const { config, connectionId, remoteAddress, remoteLabel } = options;
  return {
    connectionId,
    remoteAddress,
    remoteLabel,
    frameProvider: createFrameProvider(config),
    thermalFrameProvider: createThermalFrameProvider(config),
    irIlluminatorController: createIrIlluminatorController(config),
    reusableAfterStartup: false,
    startupState: "idle",
    startupPromise: undefined,
    preserveTimer: undefined,
    preservedUntilMs: undefined,
    stopPromise: undefined,
  };
}

function clearWarmPreviewSessionTimer(session) {
  if (!session?.preserveTimer) {
    return;
  }

  clearTimeout(session.preserveTimer);
  session.preserveTimer = undefined;
  session.preservedUntilMs = undefined;
}

async function stopWarmPreviewSession(session) {
  if (!session) {
    return;
  }

  session.connectionId = undefined;
  clearWarmPreviewSessionTimer(session);
  if (session.stopPromise) {
    await session.stopPromise;
    return;
  }

  session.stopPromise = (async () => {
    await session.frameProvider.stop().catch(() => {});
    await session.thermalFrameProvider?.stop().catch(() => {});
    await session.irIlluminatorController.stop().catch(() => {});
  })();
  await session.stopPromise;
}

function preserveWarmPreviewSession(options) {
  const { previewOwnershipState, session, remoteAddress, remoteLabel, reason } = options;
  if (
    !previewOwnershipState ||
    !session ||
    !canPreserveWarmPreviewSession(session) ||
    typeof remoteAddress !== "string" ||
    remoteAddress.length === 0 ||
    isLoopbackRemoteAddress(remoteAddress)
  ) {
    return false;
  }

  const existingPreservedSession = previewOwnershipState.preservedWarmPreviewSession;
  if (existingPreservedSession && existingPreservedSession !== session) {
    void disposePreservedWarmPreviewSession({
      previewOwnershipState,
      reason: "replaced_by_new_warm_session",
      replacementRemoteLabel: remoteLabel,
    }).catch((error) => {
      console.error("[sender-prototype] preserved warm session disposal error:", error);
    });
  }

  clearWarmPreviewSessionTimer(session);
  session.connectionId = undefined;
  session.remoteAddress = remoteAddress;
  session.remoteLabel = remoteLabel;
  session.preservedUntilMs = Date.now() + SAME_REMOTE_PREVIEW_SESSION_PRESERVE_MS;
  session.preserveTimer = setTimeout(() => {
    if (previewOwnershipState.preservedWarmPreviewSession !== session) {
      return;
    }

    previewOwnershipState.preservedWarmPreviewSession = undefined;
    console.log(
      `[sender-prototype] preview warm session expired for ${session.remoteLabel}; stopping preserved preview resources.`,
    );
    void stopWarmPreviewSession(session).catch((error) => {
      console.error(
        `[sender-prototype] preserved warm session stop failed for ${session.remoteLabel}:`,
        error,
      );
    });
  }, SAME_REMOTE_PREVIEW_SESSION_PRESERVE_MS);
  session.preserveTimer.unref?.();
  previewOwnershipState.preservedWarmPreviewSession = session;
  console.log(
    `[sender-prototype] preview warm session preserved for ${remoteLabel} after ${
      reason ?? "disconnect"
    }; waiting up to ${SAME_REMOTE_PREVIEW_SESSION_PRESERVE_MS}ms for same-remote reconnect.`,
  );
  return true;
}

function takePreservedWarmPreviewSession(options) {
  const { previewOwnershipState, connectionId, remoteAddress, remoteLabel } = options;
  const session = previewOwnershipState?.preservedWarmPreviewSession;
  if (
    !session ||
    session.stopPromise ||
    session.remoteAddress !== remoteAddress ||
    isLoopbackRemoteAddress(remoteAddress)
  ) {
    return undefined;
  }

  previewOwnershipState.preservedWarmPreviewSession = undefined;
  clearWarmPreviewSessionTimer(session);
  session.connectionId = connectionId;
  session.remoteAddress = remoteAddress;
  session.remoteLabel = remoteLabel;
  console.log(`[sender-prototype] preview warm session reused by ${remoteLabel}.`);
  return session;
}

async function disposePreservedWarmPreviewSession(options) {
  const { previewOwnershipState, reason, replacementRemoteLabel } = options;
  const session = previewOwnershipState?.preservedWarmPreviewSession;
  if (!session) {
    return false;
  }

  previewOwnershipState.preservedWarmPreviewSession = undefined;
  clearWarmPreviewSessionTimer(session);
  console.log(
    `[sender-prototype] preview warm session released from ${session.remoteLabel}${
      reason ? ` (${reason})` : ""
    }${
      replacementRemoteLabel ? ` before serving ${replacementRemoteLabel}` : ""
    }.`,
  );
  await stopWarmPreviewSession(session);
  return true;
}

function setPreviewOwnerShutdownConnection(options) {
  const { connectionId, previewOwnershipState, shutdownConnection } = options;
  if (
    !previewOwnershipState ||
    previewOwnershipState.ownerConnectionId !== connectionId
  ) {
    return;
  }

  previewOwnershipState.ownerShutdownConnection = shutdownConnection;
}

function canPreserveWarmPreviewSession(session) {
  return session?.reusableAfterStartup || isWarmPreviewSessionStartupInFlight(session);
}

function isWarmPreviewSessionStartupInFlight(session) {
  return session?.startupState === "idle" || session?.startupState === "starting";
}

function shouldKeepWarmPreviewSessionStartupAlive(options) {
  const { previewOwnershipState, session } = options;
  return Boolean(
    session &&
      !session.stopPromise &&
      (
        session.connectionId !== undefined ||
        previewOwnershipState?.preservedWarmPreviewSession === session
      ),
  );
}

function shouldStopWarmPreviewSessionForConnection(options) {
  const { previewOwnershipState, session, connectionId } = options;
  if (!session) {
    return false;
  }
  if (previewOwnershipState?.preservedWarmPreviewSession === session) {
    return false;
  }
  if (
    session.connectionId !== undefined &&
    session.connectionId !== connectionId
  ) {
    return false;
  }
  return true;
}

async function ensureWarmPreviewSessionReady(options) {
  const { config, previewOwnershipState, session } = options;
  if (!session || session.reusableAfterStartup) {
    return;
  }

  if (!session.startupPromise) {
    session.startupState = "starting";
    session.startupPromise = (async () => {
      try {
        await session.frameProvider.start();
        if (
          !shouldKeepWarmPreviewSessionStartupAlive({
            previewOwnershipState,
            session,
          })
        ) {
          await stopWarmPreviewSession(session);
          return;
        }

        await session.thermalFrameProvider?.start();
        if (
          !shouldKeepWarmPreviewSessionStartupAlive({
            previewOwnershipState,
            session,
          })
        ) {
          await stopWarmPreviewSession(session);
          return;
        }

        await session.irIlluminatorController.start();
        if (
          !shouldKeepWarmPreviewSessionStartupAlive({
            previewOwnershipState,
            session,
          })
        ) {
          await stopWarmPreviewSession(session);
          return;
        }

        await applyConfiguredOperatorSettings({
          config,
          thermalFrameProvider: session.thermalFrameProvider,
          irIlluminatorController: session.irIlluminatorController,
        });
        if (
          !shouldKeepWarmPreviewSessionStartupAlive({
            previewOwnershipState,
            session,
          })
        ) {
          await stopWarmPreviewSession(session);
          return;
        }

        session.reusableAfterStartup = true;
        session.startupState = "ready";
      } catch (error) {
        session.startupState = "failed";
        if (previewOwnershipState?.preservedWarmPreviewSession === session) {
          previewOwnershipState.preservedWarmPreviewSession = undefined;
          clearWarmPreviewSessionTimer(session);
        }
        await stopWarmPreviewSession(session).catch(() => {});
        throw error;
      } finally {
        session.startupPromise = undefined;
      }
    })();
  }

  await session.startupPromise;
}

async function resolvePreviewAccessForConnection(options) {
  const {
    config,
    connectionId,
    remoteAddress,
    remoteLabel,
    previewOwnershipState,
  } = options;
  if (
    config.provider !== "camera" ||
    config.captureBackend !== "jetson" ||
    !config.jetsonPreviewEnabled
  ) {
    return {
      connectionConfig: config,
      previewOwnerClaimed: false,
    };
  }

  if (isLoopbackRemoteAddress(remoteAddress)) {
    console.log(
      `[sender-prototype] preview denied for ${remoteLabel}: loopback clients run control-plane only so a remote XR client can claim preview ownership.`,
    );
    return {
      connectionConfig: {
        ...config,
        jetsonPreviewEnabled: false,
      },
      previewOwnerClaimed: false,
    };
  }

  if (previewOwnershipState?.ownerConnectionId !== undefined) {
    if (
      shouldWaitForSameRemotePreviewHandoff({
        remoteAddress,
        previewOwnershipState,
      })
    ) {
      const ownerRemoteLabel = previewOwnershipState.ownerRemoteLabel ?? "unknown";
      console.log(
        `[sender-prototype] preview handoff pending for ${remoteLabel}: waiting up to ${SAME_REMOTE_PREVIEW_HANDOFF_WAIT_MS}ms for ${ownerRemoteLabel} to release after same-remote reconnect.`,
      );
      requestPreviewOwnershipTakeover({
        previewOwnershipState,
        remoteLabel,
      });
      const ownershipReleased = await waitForPreviewOwnershipAvailability({
        previewOwnershipState,
        timeoutMs: SAME_REMOTE_PREVIEW_HANDOFF_WAIT_MS,
      });
      if (!ownershipReleased) {
        const rejectionReasonText =
          `same-remote preview handoff timed out waiting for ${ownerRemoteLabel} to release`;
        console.log(
          `[sender-prototype] preview handoff failed for ${remoteLabel}: ${rejectionReasonText}; reconnect rejected.`,
        );
        return {
          connectionConfig: config,
          previewOwnerClaimed: false,
          rejectConnection: true,
          rejectionReasonText,
        };
      }
    }
  }

  let reusedPreviewRuntimeSession;
  if (previewOwnershipState?.ownerConnectionId === undefined) {
    reusedPreviewRuntimeSession = takePreservedWarmPreviewSession({
      previewOwnershipState,
      connectionId,
      remoteAddress,
      remoteLabel,
    });
    if (
      !reusedPreviewRuntimeSession &&
      previewOwnershipState?.preservedWarmPreviewSession
    ) {
      await disposePreservedWarmPreviewSession({
        previewOwnershipState,
        reason: "replaced_by_different_remote_connect",
        replacementRemoteLabel: remoteLabel,
      });
    }
  }

  if (previewOwnershipState?.ownerConnectionId !== undefined) {
    console.log(
      `[sender-prototype] preview denied for ${remoteLabel}: preview owner already active (${previewOwnershipState.ownerRemoteLabel ?? "unknown"}); running control-plane only.`,
    );
    return {
      connectionConfig: {
        ...config,
        jetsonPreviewEnabled: false,
      },
      previewOwnerClaimed: false,
    };
  }

  if (previewOwnershipState) {
    previewOwnershipState.ownerConnectionId = connectionId;
    previewOwnershipState.ownerRemoteAddress = remoteAddress;
    previewOwnershipState.ownerRemoteLabel = remoteLabel;
  }
  console.log(`[sender-prototype] preview ownership assigned to ${remoteLabel}.`);
  return {
    connectionConfig: config,
    previewOwnerClaimed: true,
    reusedPreviewRuntimeSession,
  };
}

function releasePreviewOwnershipForConnection(options) {
  const { connectionId, remoteLabel, previewOwnershipState, reason } = options;
  if (
    !previewOwnershipState ||
    previewOwnershipState.ownerConnectionId !== connectionId
  ) {
    return;
  }

  const ownerRemoteLabel = previewOwnershipState.ownerRemoteLabel ?? remoteLabel;
  previewOwnershipState.ownerConnectionId = undefined;
  previewOwnershipState.ownerRemoteAddress = undefined;
  previewOwnershipState.ownerRemoteLabel = undefined;
  previewOwnershipState.ownerShutdownConnection = undefined;
  console.log(
    `[sender-prototype] preview ownership released from ${ownerRemoteLabel}${reason ? ` (${reason})` : ""}.`,
  );
}

function requestPreviewOwnershipTakeover(options) {
  const { previewOwnershipState, remoteLabel } = options;
  if (
    !previewOwnershipState ||
    previewOwnershipState.ownerConnectionId === undefined
  ) {
    return false;
  }

  const ownerRemoteLabel = previewOwnershipState.ownerRemoteLabel ?? "unknown";
  const shutdownConnection = previewOwnershipState.ownerShutdownConnection;
  if (typeof shutdownConnection !== "function") {
    return false;
  }

  console.log(
    `[sender-prototype] preview takeover requested by ${remoteLabel}: shutting down ${ownerRemoteLabel}.`,
  );
  void Promise.resolve(
    shutdownConnection({
      reason: "replaced_by_same_remote_reconnect",
      terminateSocket: true,
    }),
  ).catch((error) => {
    console.error(
      `[sender-prototype] preview takeover shutdown error for ${ownerRemoteLabel}:`,
      error,
    );
  });
  return true;
}

function shouldWaitForSameRemotePreviewHandoff(options) {
  const { remoteAddress, previewOwnershipState } = options;
  if (
    typeof remoteAddress !== "string" ||
    remoteAddress.length === 0 ||
    !previewOwnershipState
  ) {
    return false;
  }

  return (
    previewOwnershipState.ownerConnectionId !== undefined &&
    previewOwnershipState.ownerRemoteAddress === remoteAddress &&
    !isLoopbackRemoteAddress(remoteAddress)
  );
}

async function waitForPreviewOwnershipAvailability(options) {
  const { previewOwnershipState, timeoutMs } = options;
  const deadlineMs = Date.now() + Math.max(0, timeoutMs);
  while (
    previewOwnershipState?.ownerConnectionId !== undefined &&
    Date.now() < deadlineMs
  ) {
    await delayMs(PREVIEW_OWNERSHIP_RECHECK_INTERVAL_MS);
  }
  return previewOwnershipState?.ownerConnectionId === undefined;
}

function delayMs(timeoutMs) {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, timeoutMs);
    timer.unref?.();
  });
}

function isFatalSocketSendError(error) {
  const errorCode =
    error &&
    typeof error === "object" &&
    typeof error.code === "string"
      ? error.code
      : undefined;
  const errorMessage = error instanceof Error ? error.message : String(error ?? "");
  return (
    errorCode === "EPIPE" ||
    errorCode === "ECONNRESET" ||
    errorMessage.includes("EPIPE") ||
    errorMessage.includes("ECONNRESET")
  );
}

function resolveClientRemoteAddress(request) {
  const forwardedAddress = extractForwardedClientAddress(
    request?.headers?.["x-forwarded-for"],
  );
  if (forwardedAddress) {
    return forwardedAddress;
  }

  return request?.socket?.remoteAddress ?? "unknown";
}

function extractForwardedClientAddress(forwardedHeader) {
  if (typeof forwardedHeader === "string") {
    return forwardedHeader
      .split(",")
      .map((value) => value.trim())
      .find((value) => value.length > 0);
  }

  if (Array.isArray(forwardedHeader)) {
    return forwardedHeader
      .flatMap((entry) => entry.split(","))
      .map((value) => value.trim())
      .find((value) => value.length > 0);
  }

  return undefined;
}

function isLoopbackRemoteAddress(remoteAddress) {
  if (typeof remoteAddress !== "string") {
    return false;
  }

  const normalizedAddress = remoteAddress.trim().toLowerCase();
  return (
    normalizedAddress === "127.0.0.1" ||
    normalizedAddress === "::1" ||
    normalizedAddress === "::ffff:127.0.0.1"
  );
}

async function captureThermalFrameSafely(options) {
  const { thermalFrameProvider, remoteLabel } = options;
  if (!thermalFrameProvider) {
    return undefined;
  }

  try {
    return await thermalFrameProvider.getNextThermalFrame();
  } catch (error) {
    console.warn(
      `[sender-prototype] thermal frame provider warning for ${remoteLabel}: ${
        error instanceof Error ? error.message : String(error)
      }`,
    );
    return undefined;
  }
}

function createProtocolEyePayload(eye, imageFrame, frameId, streamName, imageMode) {
  const eyeLabel = eye === "left" ? "LEFT" : "RIGHT";

  return {
    eye,
    width: imageFrame.width,
    height: imageFrame.height,
    format: "image",
    contentLabel: `${streamName}:${eye}`,
    title: imageFrame.title ?? "Jetson Sender Prototype Frame",
    markerText:
      imageFrame.markerText ?? `${eyeLabel} ${String(frameId).padStart(4, "0")}`,
    backgroundHex:
      imageFrame.backgroundHex ?? (eye === "left" ? "#0f385d" : "#46185d"),
    accentHex:
      imageFrame.accentHex ?? (eye === "left" ? "#9ee6ff" : "#f0c8ff"),
    image: createProtocolImagePayload(imageFrame, imageMode),
    metadata: {
      sourceLabel: imageFrame.sourceLabel,
      mimeType: imageFrame.mimeType,
      byteSize: imageFrame.byteSize,
      ...(imageFrame.metadata ?? {}),
    },
  };
}

function mapProviderStateToSourceState(state) {
  if (
    state === "idle" ||
    state === "starting" ||
    state === "running" ||
    state === "reconnecting" ||
    state === "stopped" ||
    state === "error"
  ) {
    return state;
  }

  return "error";
}

function resolveSourceState(providerStatus) {
  if (providerStatus.captureHealthState === "retrying") {
    return "reconnecting";
  }

  if (providerStatus.captureHealthState === "terminal_failure") {
    return "error";
  }

  return mapProviderStateToSourceState(providerStatus.state);
}

async function applyConfiguredOperatorSettings(options) {
  const { config, thermalFrameProvider, irIlluminatorController } = options;

  thermalFrameProvider?.setOverlayMode(config.thermalOverlayMode);

  if (config.irEnabled) {
    await irIlluminatorController.enable();
    if (config.irLevel > 0) {
      await irIlluminatorController.setLevel(config.irLevel);
    }
    return;
  }

  await irIlluminatorController.disable();
}

function normalizeSocketMessageData(data) {
  if (typeof data === "string") {
    return data;
  }

  if (Buffer.isBuffer(data)) {
    return data.toString("utf8");
  }

  if (Array.isArray(data)) {
    return Buffer.concat(data).toString("utf8");
  }

  if (data instanceof ArrayBuffer) {
    return Buffer.from(data).toString("utf8");
  }

  if (ArrayBuffer.isView(data)) {
    return Buffer.from(data.buffer, data.byteOffset, data.byteLength).toString("utf8");
  }

  throw new Error("Unsupported control message payload type.");
}

function createSourceStatusCameraTelemetry(providerStatus) {
  if (providerStatus.providerType !== "camera" && !providerStatus.backendType) {
    return undefined;
  }

  return sanitizeSourceStatusCameraTelemetry({
    captureBackendName: providerStatus.backendType,
    bridgeMode: providerStatus.bridgeMode,
    startupValidated: providerStatus.startupValidated,
    frameWidth: providerStatus.width ?? providerStatus.outputWidth ?? providerStatus.inputWidth,
    frameHeight:
      providerStatus.height ?? providerStatus.outputHeight ?? providerStatus.inputHeight,
    frameIntervalMs: providerStatus.effectiveFrameIntervalMs,
    frameSourceMode: providerStatus.frameSourceMode,
    frameSourceName: providerStatus.frameSourceName,
    capturesAttempted: providerStatus.capturesAttempted,
    capturesSucceeded: providerStatus.capturesSucceeded,
    capturesFailed: providerStatus.capturesFailed,
    consecutiveFailureCount: providerStatus.consecutiveFailureCount,
    lastSuccessfulCaptureTime: providerStatus.lastSuccessfulCaptureTime,
    lastCaptureDurationMs: providerStatus.lastCaptureDurationMs,
    averageCaptureDurationMs: providerStatus.averageCaptureDurationMs,
    effectiveFrameIntervalMs: providerStatus.effectiveFrameIntervalMs,
    leftCameraDevice: providerStatus.leftDevice,
    rightCameraDevice: providerStatus.rightDevice,
    gstLaunchPath: providerStatus.gstLaunchPath,
    captureHealthState: providerStatus.captureHealthState,
    captureRetryCount: providerStatus.captureRetryCount,
    captureRetryDelayMs: providerStatus.captureRetryDelayMs,
    recentRetryAttempts: providerStatus.recentRetryAttempts,
    currentRetryAttempt: providerStatus.currentRetryAttempt,
    transientFailureCount: providerStatus.transientFailureCount,
    recoveryCount: providerStatus.recoveryCount,
    lastRecoveryTime: providerStatus.lastRecoveryTime,
    lastTerminalFailureTime: providerStatus.lastTerminalFailureTime,
    recentCaptureEvents: providerStatus.recentCaptureEvents,
    replaySourceIdentity: providerStatus.replaySourceIdentity,
    replayLoopEnabled: providerStatus.replayLoopEnabled,
    replayCurrentIndex: providerStatus.replayCurrentIndex,
    replayFrameCount: providerStatus.replayFrameCount,
    replayLeftSource: providerStatus.replayLeftSource,
    replayRightSource: providerStatus.replayRightSource,
    replayTimingMode: providerStatus.replayTimingMode,
    replayTimeScale: providerStatus.replayTimeScale,
    replayManifestLoaded: providerStatus.replayManifestLoaded,
    replayManifestValidated: providerStatus.replayManifestValidated,
    replayManifestErrorCount: providerStatus.replayManifestErrorCount,
    replayManifestWarningCount: providerStatus.replayManifestWarningCount,
    replayManifestSource: providerStatus.replayManifestSource,
    replayValidationSummary: providerStatus.replayValidationSummary,
    replayRecordedTimestamp: providerStatus.replayRecordedTimestamp,
    replayDelayUntilNextMs: providerStatus.replayDelayUntilNextMs,
    replayScaledDelayUntilNextMs: providerStatus.replayScaledDelayUntilNextMs,
    replayTimingOffsetMs: providerStatus.replayTimingOffsetMs,
    replayNominalLoopDurationMs: providerStatus.replayNominalLoopDurationMs,
    replayScaledLoopDurationMs: providerStatus.replayScaledLoopDurationMs,
    runtimeProfileName: providerStatus.runtimeProfileName,
    runtimeProfileType: providerStatus.runtimeProfileType,
    runtimeProfileDescription: providerStatus.runtimeProfileDescription,
    defaultProfileName: providerStatus.defaultProfileName,
    availableProfileNames: providerStatus.availableProfileNames,
    leftSensorId: providerStatus.leftSensorId,
    rightSensorId: providerStatus.rightSensorId,
    inputWidth: providerStatus.inputWidth,
    inputHeight: providerStatus.inputHeight,
    outputWidth: providerStatus.outputWidth,
    outputHeight: providerStatus.outputHeight,
    outputMode: providerStatus.outputMode,
    effectiveFps: providerStatus.effectiveFps,
    recordingContainer: providerStatus.recordingContainer,
    recordDurationSeconds: providerStatus.recordDurationSeconds,
    testDurationSeconds: providerStatus.testDurationSeconds,
    queueMaxSizeBuffers: providerStatus.queueMaxSizeBuffers,
    outputDirectory: providerStatus.outputDirectory,
    recordingActive: providerStatus.recordingActive,
    recordingOutputPath: providerStatus.recordingOutputPath,
    artifactType: providerStatus.artifactType,
    artifactPath: providerStatus.artifactPath,
    artifactSizeBytes: providerStatus.artifactSizeBytes,
    artifactCapturedAt: providerStatus.artifactCapturedAt,
    artifactMetadataSource: providerStatus.artifactMetadataSource,
    preflightOverallStatus: providerStatus.preflightOverallStatus,
    preflightOk: providerStatus.preflightOk,
    preflightPassCount: providerStatus.preflightPassCount,
    preflightWarnCount: providerStatus.preflightWarnCount,
    preflightFailCount: providerStatus.preflightFailCount,
    preflightCriticalFailCount: providerStatus.preflightCriticalFailCount,
    systemIsJetson: providerStatus.systemIsJetson,
    jetpackVersion: providerStatus.jetpackVersion,
    l4tVersion: providerStatus.l4tVersion,
    projectName: providerStatus.projectName,
    configPath: providerStatus.configPath,
    gstLaunchBinary: providerStatus.gstLaunchBinary,
  });
}

function createSourceStatusThermalTelemetry(thermalProviderStatus) {
  if (!thermalProviderStatus) {
    return undefined;
  }

  return {
    thermalAvailable: thermalProviderStatus.thermalAvailable,
    thermalBackendIdentity: thermalProviderStatus.thermalBackendIdentity,
    thermalFrameWidth: thermalProviderStatus.thermalFrameWidth,
    thermalFrameHeight: thermalProviderStatus.thermalFrameHeight,
    thermalFrameRate: thermalProviderStatus.thermalFrameRate,
    thermalOverlaySupported: thermalProviderStatus.thermalOverlaySupported,
    supportedThermalOverlayModes:
      thermalProviderStatus.supportedThermalOverlayModes,
    thermalHealthState: thermalProviderStatus.thermalHealthState,
    thermalErrorText: thermalProviderStatus.thermalErrorText,
    currentOverlayMode: thermalProviderStatus.currentOverlayMode,
    lastThermalFrameId: thermalProviderStatus.lastFrameId,
    lastThermalTimestamp: thermalProviderStatus.lastTimestampMs,
    hotspotCount: thermalProviderStatus.hotspotCount,
    paletteHint: thermalProviderStatus.paletteHint,
  };
}

function createSourceStatusIrIlluminatorStatus(irIlluminatorStatus) {
  return {
    irAvailable: irIlluminatorStatus.irAvailable,
    irBackendIdentity: irIlluminatorStatus.irBackendIdentity,
    irEnabled: irIlluminatorStatus.irEnabled,
    irLevel: irIlluminatorStatus.irLevel,
    irMaxLevel: irIlluminatorStatus.irMaxLevel,
    irControlSupported: irIlluminatorStatus.irControlSupported,
    irFaultState: irIlluminatorStatus.irFaultState,
    irErrorText: irIlluminatorStatus.irErrorText,
  };
}

function sanitizeSourceStatusCameraTelemetry(telemetry) {
  const sanitized = {};

  for (const [key, value] of Object.entries(telemetry)) {
    if (value === undefined || value === null) {
      continue;
    }

    if (SOURCE_STATUS_CAMERA_TELEMETRY_NON_NEGATIVE_NUMBER_FIELDS.has(key)) {
      if (typeof value === "number" && Number.isFinite(value) && value >= 0) {
        sanitized[key] = value;
      }
      continue;
    }

    sanitized[key] = value;
  }

  return sanitized;
}

function sanitizePrimitiveMetadataRecord(record) {
  if (!record || typeof record !== "object") {
    return {};
  }

  const sanitized = {};
  for (const [key, value] of Object.entries(record)) {
    if (value === null) {
      sanitized[key] = value;
      continue;
    }

    if (typeof value === "string" || typeof value === "boolean") {
      sanitized[key] = value;
      continue;
    }

    if (typeof value === "number" && Number.isFinite(value)) {
      sanitized[key] = value;
    }
  }

  return sanitized;
}

function createExplicitStereoFrameTimingFields(extras) {
  if (!extras || typeof extras !== "object") {
    return {};
  }

  const capturePtsMs = resolveFiniteNumberMetadata(
    extras.capturePtsMs,
    extras.previewCapturePtsMs,
  );
  const previewReceivedMs = resolveFiniteNumberMetadata(extras.previewReceivedMs);
  const captureTsMs = resolveFiniteNumberMetadata(
    extras.captureTsMs,
    extras.capture_ts_ms,
    capturePtsMs,
  );
  const encodeStartTsMs = resolveFiniteNumberMetadata(
    extras.encodeStartTsMs,
    extras.encode_start_ts_ms,
    extras.senderFrameReadyAtMs,
  );
  const encodeEndTsMs = resolveFiniteNumberMetadata(
    extras.encodeEndTsMs,
    extras.encode_end_ts_ms,
    extras.senderEnvelopeBuiltAtMs,
  );
  const publishTsMs = resolveFiniteNumberMetadata(
    extras.publishTsMs,
    extras.publish_ts_ms,
    extras.senderSocketSendAtMs,
  );

  return {
    ...(captureTsMs === undefined
      ? {}
      : {
          captureTsMs,
          capture_ts_ms: captureTsMs,
        }),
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
    ...(capturePtsMs === undefined ? {} : { capturePtsMs }),
    ...(previewReceivedMs === undefined ? {} : { previewReceivedMs }),
  };
}

function resolveFiniteNumberMetadata(...values) {
  for (const value of values) {
    if (typeof value === "number" && Number.isFinite(value)) {
      return value;
    }
  }

  return undefined;
}

function updateObservedFpsEstimate(options) {
  const { previousEstimate, previousTimestampMs, currentTimestampMs } = options;
  if (
    typeof previousTimestampMs !== "number" ||
    !Number.isFinite(previousTimestampMs) ||
    typeof currentTimestampMs !== "number" ||
    !Number.isFinite(currentTimestampMs)
  ) {
    return previousEstimate;
  }

  const intervalMs = currentTimestampMs - previousTimestampMs;
  if (!Number.isFinite(intervalMs) || intervalMs <= 0) {
    return previousEstimate;
  }

  const instantFps = 1000 / intervalMs;
  if (
    typeof previousEstimate !== "number" ||
    !Number.isFinite(previousEstimate) ||
    previousEstimate <= 0
  ) {
    return roundToTwoDecimals(instantFps);
  }

  return roundToTwoDecimals((previousEstimate * 0.8) + (instantFps * 0.2));
}

function roundToTwoDecimals(value) {
  return Math.round(value * 100) / 100;
}

function envVarEnabled(name) {
  const rawValue = process.env[name];
  if (typeof rawValue !== "string") {
    return false;
  }

  const normalized = rawValue.trim().toLowerCase();
  return !["", "0", "false", "no", "off"].includes(normalized);
}

function resolveSingleEyeMode() {
  const rawValue = process.env[SINGLE_EYE_MODE_ENV_VAR];
  if (typeof rawValue !== "string" || rawValue.trim().length === 0) {
    return undefined;
  }

  const normalized = rawValue.trim().toLowerCase();
  if (
    normalized !== SINGLE_EYE_MODE_LEFT &&
    normalized !== SINGLE_EYE_MODE_RIGHT
  ) {
    throw new Error(
      `${SINGLE_EYE_MODE_ENV_VAR} must be "${SINGLE_EYE_MODE_LEFT}" or "${SINGLE_EYE_MODE_RIGHT}".`,
    );
  }

  return normalized;
}

function resolveForcedMaxFps(options = {}) {
  const { lowLatencyModeEnabled = false } = options;
  const rawValue = process.env[FORCE_MAX_FPS_ENV_VAR];
  if (typeof rawValue !== "string" || rawValue.trim().length === 0) {
    return lowLatencyModeEnabled ? LOW_LATENCY_DEFAULT_FPS_CAP : undefined;
  }

  const parsedValue = Number(rawValue);
  if (!Number.isFinite(parsedValue) || parsedValue <= 0) {
    throw new Error(
      `${FORCE_MAX_FPS_ENV_VAR} must be a positive number when provided.`,
    );
  }

  return parsedValue;
}

function resolveForcedFrameDelayMs(baseDelayMs, forcedMaxFps) {
  if (
    typeof forcedMaxFps !== "number" ||
    !Number.isFinite(forcedMaxFps) ||
    forcedMaxFps <= 0
  ) {
    return baseDelayMs;
  }

  return Math.max(baseDelayMs, Math.round(1000 / forcedMaxFps));
}

function describeStereoFormatNote(config, providerStatus) {
  const providerType = config.provider;
  if (
    providerStatus?.backendType === "jetson" &&
    providerStatus?.bridgeMode === "jetson_runtime_preview_bridge"
  ) {
    if (config.imageMode === "binary_frame") {
      return "Jetson runtime preview bridge active. XR receives Jetson-authored left/right JPEG preview frames from a persistent Jetson-owned preview publisher through shared-memory ring-buffer slots, and the sender forwards them as binary stereo_frame WebSocket messages so the XR client can render blob-backed images without base64 or data_url materialization.";
    }

    return "Jetson runtime preview bridge active. XR receives Jetson-authored left/right JPEG preview frames from a persistent Jetson-owned preview publisher through shared-memory ring-buffer slots plus framed metadata, with lazy reduced-copy sender access that preserves the existing stereo_frame contract and real Jetson control-plane truth.";
  }

  if (providerStatus?.backendType === "jetson") {
    return "Jetson runtime control-plane bridge active. XR receives real Jetson status, profile, preflight, and bounded snapshot/record results here; continuous stereo_frame transport is intentionally disabled in this mode.";
  }

  if (providerType === "camera") {
    return "Camera snapshot provider active. Future Jetson capture backends should plug in here without changing protocol flow.";
  }

  if (providerType === "generated") {
    return "Generated test-pattern provider active. Future camera providers can replace it without changing protocol flow.";
  }

  if (providerType === "sequence") {
    return "Image-sequence provider active. Future replay or capture providers can replace it without changing protocol flow.";
  }

  return "Still-image provider active. Future Jetson camera providers can replace it without changing protocol flow.";
}

function shouldAutoSendFrames(frameProvider) {
  if (
    frameProvider &&
    typeof frameProvider.shouldAutoSendFrames === "function"
  ) {
    return frameProvider.shouldAutoSendFrames();
  }

  return true;
}

function supportsFrameProviderControlCommands(frameProvider) {
  return Boolean(
    frameProvider &&
      typeof frameProvider.handleControlCommand === "function",
  );
}

function resolveSourceStatusHeartbeatIntervalMs(config) {
  if (config.provider !== "camera") {
    return MAX_SOURCE_STATUS_HEARTBEAT_INTERVAL_MS;
  }

  const retryDelayMs =
    typeof config.captureRetryDelayMs === "number"
      ? config.captureRetryDelayMs
      : MAX_SOURCE_STATUS_HEARTBEAT_INTERVAL_MS;

  return Math.max(
    MIN_SOURCE_STATUS_HEARTBEAT_INTERVAL_MS,
    Math.min(MAX_SOURCE_STATUS_HEARTBEAT_INTERVAL_MS, Math.round(retryDelayMs)),
  );
}

function maybeLogHealthTransition(providerStatus, config, remoteLabel, state) {
  if (!config.healthLog) {
    return;
  }

  const nextKey = createHealthTransitionKey(providerStatus);
  if (!nextKey || nextKey === state.lastHealthTransitionKey) {
    return;
  }

  state.setLastHealthTransitionKey(nextKey);
  const eventLine = formatHealthEventLine(providerStatus, remoteLabel);
  if (!eventLine) {
    return;
  }

  if (providerStatus.captureHealthState === "terminal_failure") {
    console.error(eventLine);
    return;
  }

  if (providerStatus.captureHealthState === "retrying") {
    console.warn(eventLine);
    return;
  }

  console.log(eventLine);
}

function createHealthTransitionKey(providerStatus) {
  if (providerStatus.captureHealthState === "retrying") {
    return `retrying:${providerStatus.currentRetryAttempt ?? providerStatus.recentRetryAttempts ?? 0}:${
      providerStatus.lastCaptureError ?? ""
    }`;
  }

  if (
    providerStatus.captureHealthState === "recovered" &&
    typeof providerStatus.lastRecoveryTime === "number"
  ) {
    return `recovered:${providerStatus.lastRecoveryTime}`;
  }

  if (
    providerStatus.captureHealthState === "terminal_failure" &&
    typeof providerStatus.lastTerminalFailureTime === "number"
  ) {
    return `terminal_failure:${providerStatus.lastTerminalFailureTime}`;
  }

  return undefined;
}

function formatHealthEventLine(providerStatus, remoteLabel) {
  if (providerStatus.captureHealthState === "retrying") {
    return [
      "[sender-health-event]",
      `client=${remoteLabel}`,
      "event=retrying",
      `retry=${formatRetryText(providerStatus)}`,
      `delay=${formatDurationText(providerStatus.captureRetryDelayMs)}`,
      providerStatus.lastCaptureError
        ? `error=${sanitizeHealthValue(providerStatus.lastCaptureError)}`
        : undefined,
    ]
      .filter((part) => typeof part === "string" && part.length > 0)
      .join(" ");
  }

  if (providerStatus.captureHealthState === "recovered") {
    return [
      "[sender-health-event]",
      `client=${remoteLabel}`,
      "event=recovered",
      `retry=${formatRetryText(providerStatus)}`,
      typeof providerStatus.lastRecoveryTime === "number"
        ? `at=${formatTimestampText(providerStatus.lastRecoveryTime)}`
        : undefined,
    ]
      .filter((part) => typeof part === "string" && part.length > 0)
      .join(" ");
  }

  if (providerStatus.captureHealthState === "terminal_failure") {
    return [
      "[sender-health-event]",
      `client=${remoteLabel}`,
      "event=terminal_failure",
      `retry=${formatRetryText(providerStatus)}`,
      typeof providerStatus.lastTerminalFailureTime === "number"
        ? `at=${formatTimestampText(providerStatus.lastTerminalFailureTime)}`
        : undefined,
      providerStatus.lastCaptureError
        ? `error=${sanitizeHealthValue(providerStatus.lastCaptureError)}`
        : undefined,
    ]
      .filter((part) => typeof part === "string" && part.length > 0)
      .join(" ");
  }

  return undefined;
}

function formatHealthLogLine(providerStatus, config, remoteLabel) {
  const deviceSummary =
    providerStatus.leftDevice || providerStatus.rightDevice
      ? `${providerStatus.leftDevice ?? "?"} | ${providerStatus.rightDevice ?? "?"}`
      : `${config.leftCameraDevice ?? config.leftCameraId ?? "?"} | ${
          config.rightCameraDevice ?? config.rightCameraId ?? "?"
        }`;
  const replaySourceSummary =
    providerStatus.replayLeftSource || providerStatus.replayRightSource
      ? `${providerStatus.replayLeftSource ?? "?"} | ${
          providerStatus.replayRightSource ?? "?"
        }`
      : undefined;
  const captureAttemptedText =
    typeof providerStatus.capturesAttempted === "number"
      ? String(providerStatus.capturesAttempted)
      : "-";
  const captureSucceededText =
    typeof providerStatus.capturesSucceeded === "number"
      ? String(providerStatus.capturesSucceeded)
      : "-";
  const captureFailedText =
    typeof providerStatus.capturesFailed === "number"
      ? String(providerStatus.capturesFailed)
      : "-";
  const consecutiveFailureText =
    typeof providerStatus.consecutiveFailureCount === "number"
      ? String(providerStatus.consecutiveFailureCount)
      : "-";

  return [
    "[sender-health]",
    `client=${remoteLabel}`,
    `provider=${providerStatus.providerType}`,
    `state=${providerStatus.state}`,
    providerStatus.captureHealthState
      ? `health=${providerStatus.captureHealthState}`
      : undefined,
    providerStatus.backendType ? `backend=${providerStatus.backendType}` : undefined,
    providerStatus.startupValidated !== undefined
      ? `validated=${providerStatus.startupValidated ? "yes" : "no"}`
      : undefined,
    `attempts=${captureAttemptedText}`,
    `ok=${captureSucceededText}`,
    `fail=${captureFailedText}`,
    `consecutive=${consecutiveFailureText}`,
    `retry=${formatRetryText(providerStatus)}`,
    providerStatus.captureRetryDelayMs !== undefined
      ? `delay=${formatDurationText(providerStatus.captureRetryDelayMs)}`
      : undefined,
    `last=${formatDurationText(providerStatus.lastCaptureDurationMs)}`,
    `avg=${formatDurationText(providerStatus.averageCaptureDurationMs)}`,
    `interval=${formatDurationText(providerStatus.effectiveFrameIntervalMs)}`,
    typeof providerStatus.lastRecoveryTime === "number"
      ? `recovered=${formatTimestampText(providerStatus.lastRecoveryTime)}`
      : undefined,
    typeof providerStatus.lastTerminalFailureTime === "number"
      ? `terminal=${formatTimestampText(providerStatus.lastTerminalFailureTime)}`
      : undefined,
    providerStatus.replayFrameCount
      ? `replay=${providerStatus.replayCurrentIndex ?? 0}/${providerStatus.replayFrameCount}${
          providerStatus.replayLoopEnabled ? ":loop" : ""
        }`
      : undefined,
    providerStatus.replayTimingMode
      ? `timing=${providerStatus.replayTimingMode}`
      : undefined,
    typeof providerStatus.replayTimeScale === "number"
      ? `time_scale=${providerStatus.replayTimeScale}x`
      : undefined,
    providerStatus.replayManifestLoaded !== undefined
      ? `manifest=${providerStatus.replayManifestLoaded ? "yes" : "no"}`
      : undefined,
    providerStatus.replayManifestValidated !== undefined
      ? `manifest_validated=${providerStatus.replayManifestValidated ? "yes" : "no"}`
      : undefined,
    typeof providerStatus.replayManifestErrorCount === "number"
      ? `manifest_errors=${providerStatus.replayManifestErrorCount}`
      : undefined,
    typeof providerStatus.replayManifestWarningCount === "number"
      ? `manifest_warn=${providerStatus.replayManifestWarningCount}`
      : undefined,
    typeof providerStatus.replayRecordedTimestamp === "number"
      ? `recorded=${providerStatus.replayRecordedTimestamp}`
      : undefined,
    typeof providerStatus.replayDelayUntilNextMs === "number"
      ? `next=${formatDurationText(providerStatus.replayDelayUntilNextMs)}`
      : undefined,
    typeof providerStatus.replayScaledDelayUntilNextMs === "number"
      ? `scaled_next=${formatDurationText(providerStatus.replayScaledDelayUntilNextMs)}`
      : undefined,
    typeof providerStatus.replayTimingOffsetMs === "number"
      ? `offset=${formatSignedDurationText(providerStatus.replayTimingOffsetMs)}`
      : undefined,
    typeof providerStatus.replayNominalLoopDurationMs === "number"
      ? `loop=${formatDurationText(providerStatus.replayNominalLoopDurationMs)}`
      : undefined,
    typeof providerStatus.replayScaledLoopDurationMs === "number"
      ? `scaled_loop=${formatDurationText(providerStatus.replayScaledLoopDurationMs)}`
      : undefined,
    providerStatus.replaySourceIdentity
      ? `replay_source="${sanitizeHealthValue(providerStatus.replaySourceIdentity)}"`
      : undefined,
    providerStatus.replayManifestSource &&
    providerStatus.replayManifestSource !== "not_configured"
      ? `manifest_source="${sanitizeHealthValue(providerStatus.replayManifestSource)}"`
      : undefined,
    providerStatus.replayValidationSummary
      ? `validation="${sanitizeHealthValue(providerStatus.replayValidationSummary)}"`
      : undefined,
    providerStatus.recentCaptureEvents?.length
      ? `recent="${sanitizeHealthValue(
          providerStatus.recentCaptureEvents
            .map((event) => {
              return formatRecentCaptureEvent(event);
            })
            .join(" | "),
        )}"`
      : undefined,
    replaySourceSummary
      ? `targets="${sanitizeHealthValue(replaySourceSummary)}"`
      : `targets="${sanitizeHealthValue(deviceSummary)}"`,
    providerStatus.gstLaunchPath ? `gst=${providerStatus.gstLaunchPath}` : undefined,
    providerStatus.lastCaptureError
      ? `error=${sanitizeHealthValue(providerStatus.lastCaptureError)}`
      : undefined,
  ]
    .filter((part) => typeof part === "string" && part.length > 0)
    .join(" ");
}

function formatDurationText(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return "-";
  }

  return `${Math.round(value)}ms`;
}

function formatSignedDurationText(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return "-";
  }

  const roundedValue = Math.round(value);
  return `${roundedValue >= 0 ? "+" : ""}${roundedValue}ms`;
}

function formatRetryText(providerStatus) {
  const retryBudget =
    typeof providerStatus.captureRetryCount === "number"
      ? providerStatus.captureRetryCount
      : undefined;
  const retryAttempt =
    typeof providerStatus.currentRetryAttempt === "number" &&
    providerStatus.currentRetryAttempt > 0
      ? providerStatus.currentRetryAttempt
      : typeof providerStatus.recentRetryAttempts === "number"
        ? providerStatus.recentRetryAttempts
        : undefined;

  if (retryBudget === undefined && retryAttempt === undefined) {
    return "-";
  }

  return `${retryAttempt ?? 0}/${retryBudget ?? "?"}`;
}

function formatTimestampText(value) {
  return new Date(value).toISOString();
}

function sanitizeHealthValue(value) {
  return String(value).replace(/\s+/g, " ").trim();
}

function formatReplayInputConfig(replayFiles, replayDir) {
  if (Array.isArray(replayFiles) && replayFiles.length > 0) {
    return replayFiles.join(", ");
  }

  return replayDir ?? "unconfigured";
}

function resolveNextStereoFrameDelayMs(config, providerFrame, forcedMaxFps) {
  const replayDelayMs =
    config.provider === "camera" &&
    config.captureBackend === "replay" &&
    providerFrame?.extras &&
    typeof providerFrame.extras.replayScaledDelayUntilNextMs === "number"
      ? providerFrame.extras.replayScaledDelayUntilNextMs
      : config.provider === "camera" &&
          config.captureBackend === "replay" &&
          providerFrame?.extras &&
          typeof providerFrame.extras.replayDelayUntilNextMs === "number"
        ? providerFrame.extras.replayDelayUntilNextMs
      : undefined;

  if (typeof replayDelayMs === "number" && Number.isFinite(replayDelayMs)) {
    return Math.max(0, replayDelayMs);
  }

  if (
    config.provider === "camera" &&
    config.captureBackend === "jetson" &&
    config.jetsonPreviewEnabled
  ) {
    return resolveForcedFrameDelayMs(0, forcedMaxFps);
  }

  return resolveForcedFrameDelayMs(
    Math.max(1, Math.round(1000 / config.fps)),
    forcedMaxFps,
  );
}
