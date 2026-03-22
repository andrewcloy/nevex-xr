import http from "node:http";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WebSocket } from "ws";
import { decodeBinaryStereoFrameMessage } from "./jetson_binary_stereo_frame_message.mjs";

let activeFrameProvider;

vi.mock("./frame_provider_factory.mjs", () => {
  return {
    createFrameProvider: (config) => {
      if (!activeFrameProvider) {
        throw new Error("No test frame provider configured.");
      }

      return typeof activeFrameProvider === "function"
        ? activeFrameProvider(config)
        : activeFrameProvider;
    },
  };
});

const { startJetsonSenderPrototype } = await import("./sender_runtime.mjs");

describe("sender runtime", () => {
  afterEach(() => {
    activeFrameProvider = undefined;
    vi.restoreAllMocks();
  });

  it("emits source_status telemetry updates while a frame capture is stalled", async () => {
    activeFrameProvider = createStallingCameraProvider();

    const server = await startJetsonSenderPrototype(createRuntimeConfig());
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const socket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`);
    const messages = [];

    socket.on("message", (data) => {
      messages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      socket.once("open", resolve);
      socket.once("error", reject);
    });

    await waitFor(
      () => messages.some((message) => message.messageType === "stereo_frame"),
      3000,
    );

    const retryingStatusIndex = messages.findIndex((message) => {
      return (
        message.messageType === "source_status" &&
        message.payload?.cameraTelemetry?.captureHealthState === "retrying"
      );
    });
    const recoveredStatusIndex = messages.findIndex((message) => {
      return (
        message.messageType === "source_status" &&
        message.payload?.cameraTelemetry?.captureHealthState === "recovered"
      );
    });
    const stereoFrameIndex = messages.findIndex((message) => {
      return message.messageType === "stereo_frame";
    });

    expect(retryingStatusIndex).toBeGreaterThanOrEqual(0);
    expect(recoveredStatusIndex).toBeGreaterThanOrEqual(0);
    expect(stereoFrameIndex).toBeGreaterThan(retryingStatusIndex);
    expect(messages[retryingStatusIndex]?.payload?.telemetryUpdatedAtMs).toBeTypeOf(
      "number",
    );
    expect(
      messages[retryingStatusIndex]?.payload?.cameraTelemetry?.recentRetryAttempts,
    ).toBe(1);
    expect(
      messages[recoveredStatusIndex]?.payload?.cameraTelemetry?.lastRecoveryTime,
    ).toBeTypeOf("number");

    socket.close();
    await new Promise((resolve) => {
      socket.once("close", resolve);
    });
    await closeServer(server);
  });

  it("stops emitting source_status after injected heartbeat drop while frames continue", async () => {
    activeFrameProvider = createHealthyCameraProvider();

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        fps: 4,
        faultInjectHeartbeatDrop: true,
        faultInjectHeartbeatDropAfterMs: 250,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const socket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`);
    const messages = [];

    socket.on("message", (data) => {
      messages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      socket.once("open", resolve);
      socket.once("error", reject);
    });

    await waitFor(() => messages.length >= 6, 3000);
    await new Promise((resolve) => {
      setTimeout(resolve, 800);
    });

    const sourceStatusMessages = messages.filter((message) => {
      return message.messageType === "source_status";
    });
    const stereoFrameMessages = messages.filter((message) => {
      return message.messageType === "stereo_frame";
    });

    expect(sourceStatusMessages.length).toBeGreaterThanOrEqual(1);
    expect(stereoFrameMessages.length).toBeGreaterThanOrEqual(2);

    const lastSourceSequence =
      sourceStatusMessages[sourceStatusMessages.length - 1]?.sequence ?? 0;
    const laterStereoFrames = stereoFrameMessages.filter((message) => {
      return typeof message.sequence === "number" && message.sequence > lastSourceSequence;
    });
    expect(laterStereoFrames.length).toBeGreaterThanOrEqual(1);

    socket.close();
    await new Promise((resolve) => {
      socket.once("close", resolve);
    });
    await closeServer(server);
  });

  it("keeps Jetson control-plane providers in status-only mode and forwards bridge commands", async () => {
    activeFrameProvider = createJetsonControlPlaneProvider();

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const socket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`);
    const messages = [];

    socket.on("message", (data) => {
      messages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      socket.once("open", resolve);
      socket.once("error", reject);
    });

    await waitFor(() => {
      return messages.some((message) => {
        return (
          message.messageType === "source_status" &&
          message.payload?.cameraTelemetry?.runtimeProfileName ===
            "quality_1080p30"
        );
      });
    }, 3000);

    await new Promise((resolve) => {
      setTimeout(resolve, 600);
    });

    expect(
      messages.some((message) => {
        return message.messageType === "stereo_frame";
      }),
    ).toBe(false);
    expect(
      messages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("control-plane bridge")
        );
      }),
    ).toBe(true);

    socket.send(
      JSON.stringify({
        type: "session_command",
        timestampMs: Date.now(),
        payload: {
          action: "select_profile",
          profileName: "low_latency_720p60",
        },
      }),
    );

    await waitFor(() => {
      return messages.some((message) => {
        return (
          message.messageType === "source_status" &&
          message.payload?.cameraTelemetry?.runtimeProfileName ===
            "low_latency_720p60"
        );
      });
    }, 3000);

    expect(
      messages.some((message) => {
        return (
          message.messageType === "source_status" &&
          message.payload?.cameraTelemetry?.bridgeMode ===
            "jetson_runtime_control_plane" &&
          message.payload?.cameraTelemetry?.outputWidth === 2560
        );
      }),
    ).toBe(true);

    socket.close();
    await new Promise((resolve) => {
      socket.once("close", resolve);
    });
    await closeServer(server);
  });

  it("surfaces unsupported control commands as structured runtime errors", async () => {
    activeFrameProvider = createJetsonControlPlaneProvider();

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const socket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`);
    const messages = [];

    socket.on("message", (data) => {
      messages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      socket.once("open", resolve);
      socket.once("error", reject);
    });

    await waitFor(() => {
      return messages.some((message) => {
        return (
          message.messageType === "source_status" &&
          message.payload?.cameraTelemetry?.bridgeMode ===
            "jetson_runtime_control_plane"
        );
      });
    }, 3000);

    socket.send(
      JSON.stringify({
        type: "diagnostics_command",
        timestampMs: Date.now(),
        payload: {
          action: "refresh",
        },
      }),
    );

    await waitFor(() => {
      return messages.some((message) => {
        return (
          message.messageType === "error" &&
          message.payload?.code === "unsupported_control_command"
        );
      });
    }, 3000);

    expect(
      messages.some((message) => {
        return (
          message.messageType === "source_status" &&
          message.payload?.statusText ===
            "Unsupported control command: diagnostics_command."
        );
      }),
    ).toBe(true);

    socket.close();
    await new Promise((resolve) => {
      socket.once("close", resolve);
    });
    await closeServer(server);
  });

  it("streams Jetson preview bridge frames through the existing stereo_frame contract", async () => {
    activeFrameProvider = createJetsonPreviewBridgeProvider();

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        fps: 2,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const socket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const messages = [];

    socket.on("message", (data) => {
      messages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      socket.once("open", resolve);
      socket.once("error", reject);
    });

    await waitFor(() => {
      return messages.some((message) => message.messageType === "stereo_frame");
    }, 3000);

    expect(
      messages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("preview bridge active")
        );
      }),
    ).toBe(true);
    expect(
      messages.some((message) => {
        return (
          message.messageType === "source_status" &&
          message.payload?.cameraTelemetry?.bridgeMode ===
            "jetson_runtime_preview_bridge" &&
          message.payload?.cameraTelemetry?.frameSourceMode === "camera"
        );
      }),
    ).toBe(true);
    expect(
      messages.some((message) => {
        return (
          message.messageType === "stereo_frame" &&
          message.payload?.left?.image?.base64Data &&
          message.payload?.right?.image?.base64Data
        );
      }),
    ).toBe(true);

    socket.close();
    await new Promise((resolve) => {
      socket.once("close", resolve);
    });
    await closeServer(server);
  });

  it("emits binary stereo_frame messages when binary_frame image mode is enabled", async () => {
    activeFrameProvider = createJetsonPreviewBridgeProvider();

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        imageMode: "binary_frame",
        fps: 2,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const socket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const jsonMessages = [];
    const binaryMessages = [];

    socket.on("message", (data, isBinary) => {
      if (isBinary) {
        binaryMessages.push(data);
        return;
      }

      jsonMessages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      socket.once("open", resolve);
      socket.once("error", reject);
    });

    await waitFor(() => binaryMessages.length >= 1, 3000);

    const decodedFrame = decodeBinaryStereoFrameMessage(binaryMessages[0]);
    const framePayload = decodedFrame.envelope.payload ?? {};
    const frameExtras = framePayload.extras ?? {};

    expect(
      jsonMessages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.supportedImagePayloadModes?.includes("binary_frame")
        );
      }),
    ).toBe(true);
    expect(decodedFrame.envelope.messageType).toBe("stereo_frame");
    expect(decodedFrame.envelope.payload?.left?.image).toBeUndefined();
    expect(frameExtras.fpsTarget).toBe(2);
    expect(framePayload.capturePtsMs).toBe(1710201599980);
    expect(framePayload.previewReceivedMs).toBe(1710201600000);
    expect(framePayload.senderSocketSendAtMs).toBeTypeOf("number");
    expect(frameExtras.capturePtsMs).toBe(1710201599980);
    expect(frameExtras.previewReceivedMs).toBe(1710201600000);
    expect(frameExtras.senderFrameReadyAtMs).toBeTypeOf("number");
    expect(frameExtras.senderEnvelopeBuiltAtMs).toBeTypeOf("number");
    expect(frameExtras.senderSocketSendAtMs).toBeTypeOf("number");
    expect(framePayload.capturePtsMs).toBe(frameExtras.capturePtsMs);
    expect(framePayload.previewReceivedMs).toBe(frameExtras.previewReceivedMs);
    expect(framePayload.senderSocketSendAtMs).toBe(frameExtras.senderSocketSendAtMs);
    expect(frameExtras.senderEnvelopeBuiltAtMs).toBeGreaterThanOrEqual(
      frameExtras.senderFrameReadyAtMs,
    );
    expect(frameExtras.senderSocketSendAtMs).toBeGreaterThanOrEqual(
      frameExtras.senderEnvelopeBuiltAtMs,
    );
    expect(decodedFrame.leftImageBytes.toString("utf8")).toBe(
      "jetson-preview-provider-frame",
    );
    expect(decodedFrame.rightImageBytes.toString("utf8")).toBe(
      "jetson-preview-provider-frame",
    );

    socket.close();
    await new Promise((resolve) => {
      socket.once("close", resolve);
    });
    await closeServer(server);
  });

  it("shuts down normal disconnects without post-close frame provider errors", async () => {
    activeFrameProvider = createDisconnectRaceProvider();
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        fps: 100,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const socket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`);
    const messages = [];

    socket.on("message", (data) => {
      messages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      socket.once("open", resolve);
      socket.once("error", reject);
    });

    await waitFor(
      () => messages.some((message) => message.messageType === "stereo_frame"),
      3000,
    );
    await activeFrameProvider.waitForSecondCaptureStarted();

    await new Promise((resolve) => {
      socket.once("close", resolve);
      socket.close();
    });
    await new Promise((resolve) => {
      setTimeout(resolve, 100);
    });

    const errorLines = errorSpy.mock.calls.map((call) => {
      return call
        .map((entry) => {
          return entry instanceof Error ? entry.message : String(entry);
        })
        .join(" ");
    });

    expect(
      errorLines.some((line) => line.includes("frame provider error")),
    ).toBe(false);
    expect(
      errorLines.some((line) => {
        return (
          line.includes("Provider is not started.") ||
          line.includes("Camera snapshot provider is not running.")
        );
      }),
    ).toBe(false);

    await closeServer(server);
  });

  it("keeps preview single-owner by downgrading loopback and later non-owner clients", async () => {
    const previewModeByConnection = [];
    const logSpy = vi.spyOn(console, "log").mockImplementation(() => {});
    activeFrameProvider = (config) => {
      previewModeByConnection.push(Boolean(config.jetsonPreviewEnabled));
      return config.jetsonPreviewEnabled
        ? createJetsonPreviewBridgeProvider()
        : createJetsonControlPlaneProvider();
    };

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        fps: 4,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const loopbackSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`);
    const loopbackMessages = [];
    loopbackSocket.on("message", (data) => {
      loopbackMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      loopbackSocket.once("open", resolve);
      loopbackSocket.once("error", reject);
    });
    await waitFor(() => {
      return loopbackMessages.some((message) => message.messageType === "source_status");
    }, 3000);

    const xrSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const xrMessages = [];
    xrSocket.on("message", (data) => {
      xrMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      xrSocket.once("open", resolve);
      xrSocket.once("error", reject);
    });
    await waitFor(() => {
      return xrMessages.some((message) => message.messageType === "stereo_frame");
    }, 3000);

    const secondRemoteSocket = new WebSocket(
      `ws://127.0.0.1:${address.port}/jetson/messages`,
      {
        headers: {
          "x-forwarded-for": "192.168.1.236",
        },
      },
    );
    const secondRemoteMessages = [];
    secondRemoteSocket.on("message", (data) => {
      secondRemoteMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      secondRemoteSocket.once("open", resolve);
      secondRemoteSocket.once("error", reject);
    });
    await waitFor(() => {
      return secondRemoteMessages.some(
        (message) => message.messageType === "source_status",
      );
    }, 3000);
    await new Promise((resolve) => {
      setTimeout(resolve, 400);
    });

    expect(previewModeByConnection).toEqual([false, true, false]);
    expect(
      loopbackMessages.some((message) => message.messageType === "stereo_frame"),
    ).toBe(false);
    expect(
      secondRemoteMessages.some((message) => message.messageType === "stereo_frame"),
    ).toBe(false);
    expect(
      loopbackMessages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("control-plane bridge")
        );
      }),
    ).toBe(true);
    expect(
      xrMessages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("preview bridge active")
        );
      }),
    ).toBe(true);
    expect(
      secondRemoteMessages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("control-plane bridge")
        );
      }),
    ).toBe(true);

    const logLines = logSpy.mock.calls.map((call) => call.join(" "));
    expect(
      logLines.some((line) => {
        return (
          line.includes("preview denied for 127.0.0.1:") &&
          line.includes("loopback clients run control-plane only")
        );
      }),
    ).toBe(true);
    expect(
      logLines.some((line) => {
        return line.includes("preview ownership assigned to 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      logLines.some((line) => {
        return (
          line.includes("preview denied for 192.168.1.236:") &&
          line.includes("preview owner already active (192.168.1.235:")
        );
      }),
    ).toBe(true);

    const loopbackClosed = new Promise((resolve) => {
      loopbackSocket.once("close", resolve);
    });
    const xrClosed = new Promise((resolve) => {
      xrSocket.once("close", resolve);
    });
    const secondRemoteClosed = new Promise((resolve) => {
      secondRemoteSocket.once("close", resolve);
    });
    loopbackSocket.close();
    xrSocket.close();
    secondRemoteSocket.close();
    await Promise.all([loopbackClosed, xrClosed, secondRemoteClosed]);
    await closeServer(server);
  });

  it("releases preview ownership when the owner disconnects before first frame", async () => {
    const previewModeByConnection = [];
    const logSpy = vi.spyOn(console, "log").mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    activeFrameProvider = (config) => {
      previewModeByConnection.push(Boolean(config.jetsonPreviewEnabled));
      return config.jetsonPreviewEnabled
        ? createInitialFrameStallPreviewProvider()
        : createJetsonControlPlaneProvider();
    };

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        fps: 4,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const getLogLines = () => logSpy.mock.calls.map((call) => call.join(" "));

    const firstSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const firstMessages = [];
    firstSocket.on("message", (data) => {
      firstMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      firstSocket.once("open", resolve);
      firstSocket.once("error", reject);
    });
    await waitFor(() => firstMessages.length >= 3, 3000);

    const firstClosed = new Promise((resolve) => {
      firstSocket.once("close", resolve);
    });
    firstSocket.close();
    await firstClosed;
    await waitFor(() => {
      return getLogLines().some((line) => {
        return line.includes("preview ownership released from 192.168.1.235:");
      });
    }, 3000);

    const secondSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.236",
      },
    });
    const secondMessages = [];
    secondSocket.on("message", (data) => {
      secondMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      secondSocket.once("open", resolve);
      secondSocket.once("error", reject);
    });
    await waitFor(() => secondMessages.length >= 3, 3000);

    expect(previewModeByConnection).toEqual([true, true]);
    expect(
      firstMessages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("preview bridge active")
        );
      }),
    ).toBe(true);
    expect(
      secondMessages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("preview bridge active")
        );
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview ownership assigned to 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview ownership assigned to 192.168.1.236:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview denied for 192.168.1.236:");
      }),
    ).toBe(false);

    const errorLines = errorSpy.mock.calls.map((call) => {
      return call
        .map((entry) => {
          return entry instanceof Error ? entry.message : String(entry);
        })
        .join(" ");
    });
    expect(
      errorLines.some((line) => line.includes("frame provider error")),
    ).toBe(false);
    expect(
      errorLines.some((line) => {
        return (
          line.includes("Provider is not started.") ||
          line.includes("Camera snapshot provider is not running.")
        );
      }),
    ).toBe(false);

    const secondClosed = new Promise((resolve) => {
      secondSocket.once("close", resolve);
    });
    secondSocket.close();
    await secondClosed;
    await closeServer(server);
  });

  it("hands same-remote reconnects to the new live owner without leaving a zombie session", async () => {
    const previewModeByConnection = [];
    const logSpy = vi.spyOn(console, "log").mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    activeFrameProvider = (config) => {
      previewModeByConnection.push(Boolean(config.jetsonPreviewEnabled));
      return config.jetsonPreviewEnabled
        ? createJetsonPreviewBridgeProvider()
        : createJetsonControlPlaneProvider();
    };

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        imageMode: "binary_frame",
        fps: 4,
        healthLog: true,
        healthLogIntervalMs: 100,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const getLogLines = () => logSpy.mock.calls.map((call) => call.join(" "));

    const firstSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const firstJsonMessages = [];
    const firstBinaryMessages = [];
    firstSocket.on("message", (data, isBinary) => {
      if (isBinary) {
        firstBinaryMessages.push(data);
        return;
      }
      firstJsonMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      firstSocket.once("open", resolve);
      firstSocket.once("error", reject);
    });
    await waitFor(() => {
      return firstBinaryMessages.length >= 1;
    }, 3000);

    const firstClosed = new Promise((resolve) => {
      firstSocket.once("close", resolve);
    });

    const secondSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const secondJsonMessages = [];
    const secondBinaryMessages = [];
    secondSocket.on("message", (data, isBinary) => {
      if (isBinary) {
        secondBinaryMessages.push(data);
        return;
      }
      secondJsonMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      secondSocket.once("open", resolve);
      secondSocket.once("error", reject);
    });
    const secondRemoteLabel = `192.168.1.235:${getClientLocalPort(secondSocket)}`;

    await firstClosed;

    await waitFor(() => {
      return secondBinaryMessages.length >= 1;
    }, 3000);
    await waitFor(() => {
      return getMaxAttemptsForClient(getLogLines(), secondRemoteLabel) > 0;
    }, 3000);

    expect(previewModeByConnection).toEqual([true]);
    expect(
      secondJsonMessages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("preview bridge active")
        );
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview handoff pending for 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview takeover requested by 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().filter((line) => {
        return line.includes("preview ownership assigned to 192.168.1.235:");
      }).length,
    ).toBe(2);
    expect(
      getLogLines().some((line) => {
        return (
          line.includes("preview ownership released from 192.168.1.235:") &&
          line.includes("replaced_by_same_remote_reconnect")
        );
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview denied for 192.168.1.235:");
      }),
    ).toBe(false);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview warm session preserved for 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview warm session reused by 192.168.1.235:");
      }),
    ).toBe(true);
    expect(getMaxAttemptsForClient(getLogLines(), secondRemoteLabel)).toBeGreaterThan(0);

    const errorLines = errorSpy.mock.calls.map((call) => {
      return call
        .map((entry) => {
          return entry instanceof Error ? entry.message : String(entry);
        })
        .join(" ");
    });
    expect(
      errorLines.some((line) => line.includes("frame provider error")),
    ).toBe(false);

    const secondClosed = new Promise((resolve) => {
      secondSocket.once("close", resolve);
    });
    secondSocket.close();
    await secondClosed;
    await closeServer(server);
  });

  it("releases a broken preview owner on fatal send error so the next same-remote reconnect can stream", async () => {
    const previewModeByConnection = [];
    const logSpy = vi.spyOn(console, "log").mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    activeFrameProvider = (config) => {
      previewModeByConnection.push(Boolean(config.jetsonPreviewEnabled));
      return config.jetsonPreviewEnabled
        ? createJetsonPreviewBridgeProvider()
        : createJetsonControlPlaneProvider();
    };

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        imageMode: "binary_frame",
        fps: 4,
        healthLog: true,
        healthLogIntervalMs: 100,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const getLogLines = () => logSpy.mock.calls.map((call) => call.join(" "));

    const firstSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const firstJsonMessages = [];
    const firstBinaryMessages = [];
    firstSocket.on("message", (data, isBinary) => {
      if (isBinary) {
        firstBinaryMessages.push(data);
        return;
      }
      firstJsonMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      firstSocket.once("open", resolve);
      firstSocket.once("error", reject);
    });
    await waitFor(() => {
      return firstBinaryMessages.length >= 1;
    }, 3000);

    const [firstServerSocket] = [...server.clients];
    if (!firstServerSocket) {
      throw new Error("Expected the server to track the connected owner socket.");
    }

    const firstClosed = new Promise((resolve) => {
      firstSocket.once("close", resolve);
    });
    const brokenPipeError = Object.assign(new Error("Simulated broken pipe."), {
      code: "EPIPE",
    });
    const originalFirstServerSocketSend = firstServerSocket.send.bind(firstServerSocket);
    vi.spyOn(firstServerSocket, "send").mockImplementation((...args) => {
      const options =
        args[1] && typeof args[1] === "object" && !Buffer.isBuffer(args[1])
          ? args[1]
          : undefined;
      const callback =
        typeof args[1] === "function"
          ? args[1]
          : typeof args[2] === "function"
            ? args[2]
            : undefined;
      if (options?.binary) {
        callback?.(brokenPipeError);
        return undefined;
      }
      return originalFirstServerSocketSend(...args);
    });

    await firstClosed;
    await waitFor(() => {
      return getLogLines().some((line) => {
        return (
          line.includes("preview ownership released from 192.168.1.235:") &&
          line.includes("socket_send_error")
        );
      });
    }, 3000);

    const secondSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const secondJsonMessages = [];
    const secondBinaryMessages = [];
    secondSocket.on("message", (data, isBinary) => {
      if (isBinary) {
        secondBinaryMessages.push(data);
        return;
      }
      secondJsonMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      secondSocket.once("open", resolve);
      secondSocket.once("error", reject);
    });
    const secondRemoteLabel = `192.168.1.235:${getClientLocalPort(secondSocket)}`;

    await waitFor(() => {
      return secondBinaryMessages.length >= 1;
    }, 3000);
    await waitFor(() => {
      return getMaxAttemptsForClient(getLogLines(), secondRemoteLabel) > 0;
    }, 3000);

    expect(previewModeByConnection).toEqual([true]);
    expect(
      secondJsonMessages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("preview bridge active")
        );
      }),
    ).toBe(true);
    expect(
      getLogLines().filter((line) => {
        return line.includes("preview ownership assigned to 192.168.1.235:");
      }).length,
    ).toBe(2);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview denied for 192.168.1.235:");
      }),
    ).toBe(false);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview warm session preserved for 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview warm session reused by 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("[sender-binary-debug] first json send success for 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return (
          line.includes("[sender-binary-debug] first binary send success for 192.168.1.235:") &&
          line.includes("frame_id=1")
        );
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return (
          line.includes("[sender-binary-debug] first binary send error for 192.168.1.235:") &&
          line.includes("code=EPIPE") &&
          line.includes("json_send_successes=") &&
          line.includes("binary_send_successes=")
        );
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return (
          line.includes("[sender-binary-debug] socket close for 192.168.1.235:") &&
          line.includes("binary_send_errors=1")
        );
      }),
    ).toBe(true);
    expect(getMaxAttemptsForClient(getLogLines(), secondRemoteLabel)).toBeGreaterThan(0);

    const errorLines = errorSpy.mock.calls.map((call) => {
      return call
        .map((entry) => {
          return entry instanceof Error ? entry.message : String(entry);
        })
        .join(" ");
    });
    expect(
      errorLines.some((line) => {
        return (
          line.includes("Simulated broken pipe.") &&
          line.includes("send error for 192.168.1.235:")
        );
      }),
    ).toBe(true);
    expect(
      errorLines.some((line) => line.includes("frame provider error")),
    ).toBe(false);

    const secondClosed = new Promise((resolve) => {
      secondSocket.once("close", resolve);
    });
    secondSocket.close();
    await secondClosed;
    await closeServer(server);
  });

  it("aborts late preview startup after disconnect and lets the next owner stream", async () => {
    const previewModeByConnection = [];
    let previewProviderConnectionCount = 0;
    const logSpy = vi.spyOn(console, "log").mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    activeFrameProvider = (config) => {
      previewModeByConnection.push(Boolean(config.jetsonPreviewEnabled));
      if (!config.jetsonPreviewEnabled) {
        return createJetsonControlPlaneProvider();
      }

      previewProviderConnectionCount += 1;
      return previewProviderConnectionCount === 1
        ? createSlowStartPreviewProvider()
        : createJetsonPreviewBridgeProvider();
    };

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        fps: 4,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const getLogLines = () => logSpy.mock.calls.map((call) => call.join(" "));

    const firstSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const firstMessages = [];
    firstSocket.on("message", (data) => {
      firstMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      firstSocket.once("open", resolve);
      firstSocket.once("error", reject);
    });
    await waitFor(() => firstMessages.length >= 2, 3000);

    const firstClosed = new Promise((resolve) => {
      firstSocket.once("close", resolve);
    });
    firstSocket.close();
    await firstClosed;
    await waitFor(() => {
      return getLogLines().some((line) => {
        return line.includes("preview ownership released from 192.168.1.235:");
      });
    }, 3000);

    const secondSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.236",
      },
    });
    const secondMessages = [];
    secondSocket.on("message", (data) => {
      secondMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      secondSocket.once("open", resolve);
      secondSocket.once("error", reject);
    });
    await waitFor(() => {
      return secondMessages.some((message) => message.messageType === "stereo_frame");
    }, 3000);

    expect(previewModeByConnection).toEqual([true, true]);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview ownership assigned to 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview ownership assigned to 192.168.1.236:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview denied for 192.168.1.236:");
      }),
    ).toBe(false);
    expect(
      getLogLines().some((line) => {
        return line.includes("provider ready for 192.168.1.235:");
      }),
    ).toBe(false);
    expect(
      secondMessages.some((message) => {
        return (
          message.messageType === "capabilities" &&
          message.payload?.stereoFormatNote?.includes("preview bridge active")
        );
      }),
    ).toBe(true);

    const errorLines = errorSpy.mock.calls.map((call) => {
      return call
        .map((entry) => {
          return entry instanceof Error ? entry.message : String(entry);
        })
        .join(" ");
    });
    expect(
      errorLines.some((line) => line.includes("frame provider error")),
    ).toBe(false);

    const secondClosed = new Promise((resolve) => {
      secondSocket.once("close", resolve);
    });
    secondSocket.close();
    await secondClosed;
    await closeServer(server);
  });

  it("reuses a warm same-remote preview session across reconnects before first frame", async () => {
    const previewModeByConnection = [];
    const createdPreviewProviders = [];
    const logSpy = vi.spyOn(console, "log").mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    activeFrameProvider = (config) => {
      previewModeByConnection.push(Boolean(config.jetsonPreviewEnabled));
      if (!config.jetsonPreviewEnabled) {
        return createJetsonControlPlaneProvider();
      }

      const provider = createWarmReconnectPreviewProvider({
        firstFrameDelayMs: 450,
      });
      createdPreviewProviders.push(provider);
      return provider;
    };

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        fps: 60,
        healthLog: true,
        healthLogIntervalMs: 100,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const getLogLines = () => logSpy.mock.calls.map((call) => call.join(" "));

    const firstSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const firstMessages = [];
    firstSocket.on("message", (data) => {
      firstMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      firstSocket.once("open", resolve);
      firstSocket.once("error", reject);
    });
    const firstRemoteLabel = `192.168.1.235:${getClientLocalPort(firstSocket)}`;
    await waitFor(() => {
      return getLogLines().some((line) => {
        return line.includes(`provider ready for ${firstRemoteLabel}:`);
      });
    }, 3000);
    await new Promise((resolve) => {
      setTimeout(resolve, 200);
    });

    const firstClosed = new Promise((resolve) => {
      firstSocket.once("close", resolve);
    });
    firstSocket.close();
    await firstClosed;
    await waitFor(() => {
      return getLogLines().some((line) => {
        return line.includes("preview warm session preserved for 192.168.1.235:");
      });
    }, 3000);

    const secondSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const secondMessages = [];
    let secondOpenedAtMs;
    secondSocket.on("message", (data) => {
      secondMessages.push({
        elapsedMs:
          typeof secondOpenedAtMs === "number" ? Date.now() - secondOpenedAtMs : undefined,
        message: JSON.parse(data.toString("utf8")),
      });
    });
    await new Promise((resolve, reject) => {
      secondSocket.once("open", () => {
        secondOpenedAtMs = Date.now();
        resolve(undefined);
      });
      secondSocket.once("error", reject);
    });
    const secondRemoteLabel = `192.168.1.235:${getClientLocalPort(secondSocket)}`;

    await waitFor(() => {
      return secondMessages.some((entry) => entry.message.messageType === "stereo_frame");
    }, 3000);
    await waitFor(() => {
      return getMaxAttemptsForClient(getLogLines(), secondRemoteLabel) > 0;
    }, 3000);

    const firstReconnectStereoFrame = secondMessages.find((entry) => {
      return entry.message.messageType === "stereo_frame";
    });
    expect(firstReconnectStereoFrame?.elapsedMs).toBeLessThan(350);
    expect(previewModeByConnection).toEqual([true]);
    expect(createdPreviewProviders).toHaveLength(1);
    expect(createdPreviewProviders[0]?.getStartCount()).toBe(1);
    expect(createdPreviewProviders[0]?.getStopCount()).toBe(0);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview warm session reused by 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return (
          line.includes(`provider ready for ${secondRemoteLabel}:`) &&
          line.includes("warm session reused")
        );
      }),
    ).toBe(true);
    expect(getMaxAttemptsForClient(getLogLines(), secondRemoteLabel)).toBeGreaterThan(0);

    const errorLines = errorSpy.mock.calls.map((call) => {
      return call
        .map((entry) => {
          return entry instanceof Error ? entry.message : String(entry);
        })
        .join(" ");
    });
    expect(
      errorLines.some((line) => line.includes("frame provider error")),
    ).toBe(false);

    const secondClosed = new Promise((resolve) => {
      secondSocket.once("close", resolve);
    });
    secondSocket.close();
    await secondClosed;
    await closeServer(server);
    await createdPreviewProviders[0]?.stop();
  });

  it("reuses an in-flight same-remote preview startup during supersede", async () => {
    const previewModeByConnection = [];
    const createdPreviewProviders = [];
    const logSpy = vi.spyOn(console, "log").mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    activeFrameProvider = (config) => {
      previewModeByConnection.push(Boolean(config.jetsonPreviewEnabled));
      if (!config.jetsonPreviewEnabled) {
        return createJetsonControlPlaneProvider();
      }

      const provider = createWarmReconnectPreviewProvider({
        startDelayMs: 400,
        firstFrameDelayMs: 80,
      });
      createdPreviewProviders.push(provider);
      return provider;
    };

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        fps: 60,
        healthLog: true,
        healthLogIntervalMs: 100,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const getLogLines = () => logSpy.mock.calls.map((call) => call.join(" "));

    const firstSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const firstMessages = [];
    firstSocket.on("message", (data) => {
      firstMessages.push(JSON.parse(data.toString("utf8")));
    });
    await new Promise((resolve, reject) => {
      firstSocket.once("open", resolve);
      firstSocket.once("error", reject);
    });
    const firstRemoteLabel = `192.168.1.235:${getClientLocalPort(firstSocket)}`;
    const firstClosed = new Promise((resolve) => {
      firstSocket.once("close", resolve);
    });

    await new Promise((resolve) => {
      setTimeout(resolve, 75);
    });

    const secondSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const secondMessages = [];
    let secondOpenedAtMs;
    secondSocket.on("message", (data) => {
      secondMessages.push({
        elapsedMs:
          typeof secondOpenedAtMs === "number" ? Date.now() - secondOpenedAtMs : undefined,
        message: JSON.parse(data.toString("utf8")),
      });
    });
    await new Promise((resolve, reject) => {
      secondSocket.once("open", () => {
        secondOpenedAtMs = Date.now();
        resolve(undefined);
      });
      secondSocket.once("error", reject);
    });
    const secondRemoteLabel = `192.168.1.235:${getClientLocalPort(secondSocket)}`;

    await firstClosed;
    await waitFor(() => {
      return secondMessages.some((entry) => entry.message.messageType === "stereo_frame");
    }, 3000);
    await waitFor(() => {
      return getMaxAttemptsForClient(getLogLines(), secondRemoteLabel) > 0;
    }, 3000);

    const firstReconnectStereoFrame = secondMessages.find((entry) => {
      return entry.message.messageType === "stereo_frame";
    });
    expect(firstReconnectStereoFrame?.elapsedMs).toBeLessThan(900);
    expect(previewModeByConnection).toEqual([true]);
    expect(createdPreviewProviders).toHaveLength(1);
    expect(createdPreviewProviders[0]?.getStartCount()).toBe(1);
    expect(createdPreviewProviders[0]?.getStopCount()).toBe(0);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview takeover requested by 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return (
          line.includes("preview warm session preserved for 192.168.1.235:") &&
          line.includes("replaced_by_same_remote_reconnect")
        );
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes("preview warm session reused by 192.168.1.235:");
      }),
    ).toBe(true);
    expect(
      getLogLines().some((line) => {
        return line.includes(`provider ready for ${firstRemoteLabel}:`);
      }),
    ).toBe(false);
    expect(
      getLogLines().some((line) => {
        return (
          line.includes(`provider ready for ${secondRemoteLabel}:`) &&
          line.includes("warm session reused")
        );
      }),
    ).toBe(true);
    expect(getMaxAttemptsForClient(getLogLines(), secondRemoteLabel)).toBeGreaterThan(0);

    const errorLines = errorSpy.mock.calls.map((call) => {
      return call
        .map((entry) => {
          return entry instanceof Error ? entry.message : String(entry);
        })
        .join(" ");
    });
    expect(
      errorLines.some((line) => line.includes("frame provider error")),
    ).toBe(false);

    const secondClosed = new Promise((resolve) => {
      secondSocket.once("close", resolve);
    });
    secondSocket.close();
    await secondClosed;
    await closeServer(server);
    await createdPreviewProviders[0]?.stop();
  });

  it("handles socket errors without post-teardown provider noise and accepts a new client", async () => {
    activeFrameProvider = createDisconnectRaceProvider();
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        fps: 100,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const firstSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`);
    const firstMessages = [];

    firstSocket.on("message", (data) => {
      firstMessages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      firstSocket.once("open", resolve);
      firstSocket.once("error", reject);
    });

    await waitFor(
      () => firstMessages.some((message) => message.messageType === "stereo_frame"),
      3000,
    );
    await activeFrameProvider.waitForSecondCaptureStarted();

    const [serverSocket] = [...server.clients];
    if (!serverSocket) {
      throw new Error("Expected the server to track the connected client socket.");
    }

    const firstClosed = new Promise((resolve) => {
      firstSocket.once("close", resolve);
    });
    const simulatedSocketError = new Error("Simulated interrupted connection.");
    serverSocket.emit("error", simulatedSocketError);
    await firstClosed;
    await new Promise((resolve) => {
      setTimeout(resolve, 100);
    });

    const errorLines = errorSpy.mock.calls.map((call) => {
      return call
        .map((entry) => {
          return entry instanceof Error ? entry.message : String(entry);
        })
        .join(" ");
    });

    expect(
      errorLines.some((line) => {
        return (
          line.includes("socket error for") &&
          line.includes("Simulated interrupted connection.")
        );
      }),
    ).toBe(true);
    expect(
      errorLines.some((line) => line.includes("frame provider error")),
    ).toBe(false);
    expect(
      errorLines.some((line) => {
        return (
          line.includes("Provider is not started.") ||
          line.includes("Camera snapshot provider is not running.")
        );
      }),
    ).toBe(false);

    activeFrameProvider = createHealthyCameraProvider();
    const secondSocket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`);
    const secondMessages = [];

    secondSocket.on("message", (data) => {
      secondMessages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      secondSocket.once("open", resolve);
      secondSocket.once("error", reject);
    });

    await waitFor(
      () => secondMessages.some((message) => message.messageType === "stereo_frame"),
      3000,
    );

    secondSocket.close();
    await new Promise((resolve) => {
      secondSocket.once("close", resolve);
    });
    await closeServer(server);
  });

  it("shuts down active client frame providers on SIGTERM", async () => {
    activeFrameProvider = createHealthyCameraProvider();
    const stopSpy = vi.spyOn(activeFrameProvider, "stop");
    const exitSpy = vi.spyOn(process, "exit").mockImplementation(() => {});

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        fps: 100,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const socket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`);
    const messages = [];

    socket.on("message", (data) => {
      messages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      socket.once("open", resolve);
      socket.once("error", reject);
    });

    await waitFor(
      () => messages.some((message) => message.messageType === "stereo_frame"),
      3000,
    );

    const socketClosed = new Promise((resolve) => {
      socket.once("close", resolve);
    });
    const serverClosed = new Promise((resolve) => {
      server.once("close", resolve);
    });

    process.emit("SIGTERM");

    await socketClosed;
    await serverClosed;
    await waitFor(() => stopSpy.mock.calls.length >= 1, 3000);
    await waitFor(() => exitSpy.mock.calls.length >= 1, 3000);

    expect(stopSpy).toHaveBeenCalledTimes(1);
    expect(exitSpy).toHaveBeenCalledWith(0);
  });

  it("bridges live thermal hotspot annotations into Jetson stereo frames", async () => {
    activeFrameProvider = createJetsonPreviewBridgeProvider();
    const thermalService = await startMockThermalService();

    const server = await startJetsonSenderPrototype(
      createRuntimeConfig({
        captureBackend: "jetson",
        jetsonPreviewEnabled: true,
        fps: 4,
        thermalBaseUrl: thermalService.baseUrl,
      }),
    );
    await waitForServerListening(server);
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP server address.");
    }

    const socket = new WebSocket(`ws://127.0.0.1:${address.port}/jetson/messages`, {
      headers: {
        "x-forwarded-for": "192.168.1.235",
      },
    });
    const messages = [];
    socket.on("message", (data) => {
      messages.push(JSON.parse(data.toString("utf8")));
    });

    await new Promise((resolve, reject) => {
      socket.once("open", resolve);
      socket.once("error", reject);
    });

    await waitFor(() => {
      return messages.some((message) => {
        return (
          message.messageType === "stereo_frame" &&
          message.payload?.thermalFrame?.hotspotAnnotations?.length === 2
        );
      });
    }, 4000);

    const capabilitiesMessage = messages.find((message) => {
      return message.messageType === "capabilities";
    });
    const sourceStatusMessage = messages.find((message) => {
      return (
        message.messageType === "source_status" &&
        message.payload?.thermalTelemetry?.hotspotCount === 2
      );
    });
    const stereoFrameMessage = messages.find((message) => {
      return (
        message.messageType === "stereo_frame" &&
        message.payload?.thermalFrame?.hotspotAnnotations?.length === 2
      );
    });

    expect(capabilitiesMessage?.payload?.thermalAvailable).toBe(true);
    expect(capabilitiesMessage?.payload?.thermalOverlaySupported).toBe(true);
    expect(sourceStatusMessage?.payload?.thermalTelemetry?.hotspotCount).toBe(2);
    expect(sourceStatusMessage?.payload?.thermalTelemetry?.paletteHint).toBe(
      "grayscale",
    );
    expect(stereoFrameMessage?.payload?.thermalFrame?.width).toBe(32);
    expect(stereoFrameMessage?.payload?.thermalFrame?.height).toBe(24);
    expect(
      stereoFrameMessage?.payload?.thermalFrame?.thermalValues?.length,
    ).toBe(32 * 24);
    expect(
      stereoFrameMessage?.payload?.thermalFrame?.hotspotAnnotations?.[0]?.id,
    ).toBe("hot-target-1");
    expect(
      stereoFrameMessage?.payload?.thermalFrame?.hotspotAnnotations?.[0]?.temperatureC,
    ).toBeGreaterThan(35);

    socket.close();
    await new Promise((resolve) => {
      socket.once("close", resolve);
    });
    await closeServer(server);
    await closeHttpServer(thermalService.server);
  });
});

function createRuntimeConfig(overrides = {}) {
  return {
    host: "127.0.0.1",
    port: 0,
    path: "/jetson/messages",
    fps: 1,
    senderName: "sender_runtime_test",
    senderVersion: "0.1.0-test",
    streamName: "sender_runtime_test_stream",
    imageMode: "base64",
    provider: "camera",
    cameraProfile: "default",
    captureBackend: "gstreamer",
    jetsonPreviewEnabled: false,
    leftCameraId: "0",
    rightCameraId: "1",
    leftCameraDevice: "/dev/video0",
    rightCameraDevice: "/dev/video1",
    captureWidth: 640,
    captureHeight: 360,
    captureTimeoutMs: 3000,
    captureJpegQuality: 75,
    captureWarmupFrames: 0,
    captureRetryCount: 2,
    captureRetryDelayMs: 200,
    faultInjectEveryNCaptures: 0,
    faultInjectFailureCount: 1,
    faultInjectMode: "transient",
    faultInjectStartAfterCaptures: 0,
    faultInjectHeartbeatDrop: false,
    faultInjectHeartbeatDropAfterMs: 3000,
    healthLog: false,
    healthLogIntervalMs: 5000,
    maxRecommendedPayloadBytes: 256 * 1024,
    ...overrides,
  };
}

function createStallingCameraProvider() {
  let started = false;
  let frameIndex = 0;
  let firstCapturePending = true;
  const baseFrameBytes = Buffer.from("sender-runtime-test-frame", "utf8");
  const status = {
    providerType: "camera",
    providerDisplayName: "Stalling Camera Provider",
    state: "idle",
    detailText: "Idle",
    lastError: undefined,
    backendType: "gstreamer",
    backendDisplayName: "Stubbed GStreamer Backend",
    backendState: "running",
    lastCaptureTimestampMs: undefined,
    lastCaptureError: undefined,
    leftDevice: "/dev/video0",
    rightDevice: "/dev/video1",
    capturesAttempted: 0,
    capturesSucceeded: 0,
    capturesFailed: 0,
    lastSuccessfulCaptureTime: undefined,
    lastCaptureDurationMs: undefined,
    averageCaptureDurationMs: undefined,
    effectiveFrameIntervalMs: undefined,
    consecutiveFailureCount: 0,
    startupValidated: true,
    gstLaunchPath: "/usr/bin/gst-launch-1.0",
    captureHealthState: "healthy",
    captureRetryCount: 2,
    captureRetryDelayMs: 200,
    recentRetryAttempts: 0,
    currentRetryAttempt: 0,
    transientFailureCount: 0,
    recoveryCount: 0,
    lastRecoveryTime: undefined,
    lastTerminalFailureTime: undefined,
    telemetryUpdatedAtMs: Date.now(),
  };

  return {
    async start() {
      started = true;
      status.state = "running";
      status.detailText = "Ready for capture.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    async stop() {
      started = false;
      status.state = "stopped";
      status.detailText = "Stopped.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    getStatus() {
      return { ...status };
    },
    async getNextStereoFrame() {
      if (!started) {
        throw new Error("Provider is not started.");
      }

      frameIndex += 1;
      status.capturesAttempted = frameIndex;

      if (firstCapturePending) {
        firstCapturePending = false;
        return new Promise((resolve) => {
          setTimeout(() => {
            status.captureHealthState = "retrying";
            status.detailText = "Retrying capture 1/2 after a transient timeout.";
            status.recentRetryAttempts = 1;
            status.currentRetryAttempt = 1;
            status.transientFailureCount = 1;
            status.lastCaptureError = "Transient timeout";
            status.telemetryUpdatedAtMs = Date.now();
          }, 50);

          setTimeout(() => {
            const timestampMs = Date.now();
            status.captureHealthState = "recovered";
            status.detailText = "Recovered after 1 retry.";
            status.recentRetryAttempts = 1;
            status.currentRetryAttempt = 0;
            status.recoveryCount = 1;
            status.lastRecoveryTime = timestampMs;
            status.capturesSucceeded = 1;
            status.lastSuccessfulCaptureTime = timestampMs;
            status.lastCaptureTimestampMs = timestampMs;
            status.lastFrameIndex = frameIndex;
            status.lastFrameTimestampMs = timestampMs;
            status.lastCaptureDurationMs = 400;
            status.averageCaptureDurationMs = 400;
            status.lastCaptureError = undefined;
            status.lastError = undefined;
            status.telemetryUpdatedAtMs = timestampMs;
            resolve(createProviderFrame(frameIndex, timestampMs, baseFrameBytes));
          }, 450);
        });
      }

      const timestampMs = Date.now();
      status.captureHealthState = "healthy";
      status.detailText = "Captured clean frame.";
      status.recentRetryAttempts = 0;
      status.currentRetryAttempt = 0;
      status.capturesSucceeded += 1;
      status.lastSuccessfulCaptureTime = timestampMs;
      status.lastCaptureTimestampMs = timestampMs;
      status.lastFrameIndex = frameIndex;
      status.lastFrameTimestampMs = timestampMs;
      status.lastCaptureDurationMs = 50;
      status.averageCaptureDurationMs = 225;
      status.telemetryUpdatedAtMs = timestampMs;
      return createProviderFrame(frameIndex, timestampMs, baseFrameBytes);
    },
  };
}

function createHealthyCameraProvider() {
  let started = false;
  let frameIndex = 0;
  const baseFrameBytes = Buffer.from("sender-runtime-healthy-frame", "utf8");
  const status = {
    providerType: "camera",
    providerDisplayName: "Healthy Camera Provider",
    state: "idle",
    detailText: "Idle",
    lastError: undefined,
    backendType: "gstreamer",
    backendDisplayName: "Stubbed GStreamer Backend",
    backendState: "running",
    lastCaptureTimestampMs: undefined,
    lastCaptureError: undefined,
    leftDevice: "/dev/video0",
    rightDevice: "/dev/video1",
    capturesAttempted: 0,
    capturesSucceeded: 0,
    capturesFailed: 0,
    lastSuccessfulCaptureTime: undefined,
    lastCaptureDurationMs: undefined,
    averageCaptureDurationMs: undefined,
    effectiveFrameIntervalMs: undefined,
    consecutiveFailureCount: 0,
    startupValidated: true,
    gstLaunchPath: "/usr/bin/gst-launch-1.0",
    captureHealthState: "healthy",
    captureRetryCount: 2,
    captureRetryDelayMs: 200,
    recentRetryAttempts: 0,
    currentRetryAttempt: 0,
    transientFailureCount: 0,
    recoveryCount: 0,
    lastRecoveryTime: undefined,
    lastTerminalFailureTime: undefined,
    recentCaptureEvents: [],
    telemetryUpdatedAtMs: Date.now(),
  };

  return {
    async start() {
      started = true;
      status.state = "running";
      status.detailText = "Healthy capture loop running.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    async stop() {
      started = false;
      status.state = "stopped";
      status.detailText = "Stopped.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    getStatus() {
      return { ...status };
    },
    async getNextStereoFrame() {
      if (!started) {
        throw new Error("Provider is not started.");
      }

      frameIndex += 1;
      const timestampMs = Date.now();
      status.capturesAttempted = frameIndex;
      status.capturesSucceeded = frameIndex;
      status.lastSuccessfulCaptureTime = timestampMs;
      status.lastCaptureTimestampMs = timestampMs;
      status.lastFrameIndex = frameIndex;
      status.lastFrameTimestampMs = timestampMs;
      status.lastCaptureDurationMs = 40;
      status.averageCaptureDurationMs = 40;
      status.effectiveFrameIntervalMs = 250;
      status.telemetryUpdatedAtMs = timestampMs;

      return createProviderFrame(frameIndex, timestampMs, baseFrameBytes);
    },
  };
}

function createJetsonControlPlaneProvider() {
  let started = false;
  const status = {
    providerType: "camera",
    providerDisplayName: "Jetson Control Plane Provider",
    state: "idle",
    detailText: "Idle",
    lastError: undefined,
    backendType: "jetson",
    backendDisplayName: "Jetson Runtime Control Bridge Backend",
    backendState: "running",
    lastCaptureTimestampMs: undefined,
    lastCaptureError: undefined,
    leftDevice: "/dev/video0",
    rightDevice: "/dev/video1",
    capturesAttempted: 0,
    capturesSucceeded: 0,
    capturesFailed: 0,
    lastSuccessfulCaptureTime: undefined,
    lastCaptureDurationMs: undefined,
    averageCaptureDurationMs: undefined,
    effectiveFrameIntervalMs: 33.3,
    consecutiveFailureCount: 0,
    startupValidated: true,
    gstLaunchPath: "gst-launch-1.0",
    captureHealthState: "healthy",
    captureRetryCount: 0,
    captureRetryDelayMs: 0,
    recentRetryAttempts: 0,
    currentRetryAttempt: 0,
    transientFailureCount: 0,
    recoveryCount: 0,
    lastRecoveryTime: undefined,
    lastTerminalFailureTime: undefined,
    recentCaptureEvents: [],
    telemetryUpdatedAtMs: Date.now(),
    bridgeMode: "jetson_runtime_control_plane",
    frameSourceMode: "control_plane",
    frameSourceName: "jetson_runtime_bridge",
    runtimeProfileName: "quality_1080p30",
    runtimeProfileType: "operational",
    availableProfileNames: ["quality_1080p30", "low_latency_720p60"],
    inputWidth: 1920,
    inputHeight: 1080,
    outputWidth: 3840,
    outputHeight: 1080,
    width: 3840,
    height: 1080,
    outputMode: "fakesink",
    effectiveFps: 30,
    preflightOverallStatus: "pass",
    preflightPassCount: 14,
    preflightWarnCount: 0,
    preflightFailCount: 0,
    preflightCriticalFailCount: 0,
  };

  return {
    async start() {
      started = true;
      status.state = "running";
      status.detailText = "Jetson runtime control bridge ready.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    async stop() {
      started = false;
      status.state = "stopped";
      status.detailText = "Jetson runtime control bridge stopped.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    getStatus() {
      return { ...status };
    },
    shouldAutoSendFrames() {
      return false;
    },
    async handleControlCommand(command) {
      if (
        command.type === "session_command" &&
        command.payload?.action === "select_profile"
      ) {
        status.runtimeProfileName = command.payload.profileName;
        status.inputWidth = 1280;
        status.inputHeight = 720;
        status.outputWidth = 2560;
        status.outputHeight = 720;
        status.width = 2560;
        status.height = 720;
        status.effectiveFps = 60;
        status.detailText = "Jetson profile switched to low_latency_720p60.";
        status.telemetryUpdatedAtMs = Date.now();
        return {
          handled: true,
          refreshCapabilities: true,
          statusText: status.detailText,
        };
      }

      return {
        handled: false,
      };
    },
    async getNextStereoFrame() {
      if (started) {
        throw new Error("Control-plane provider should not emit stereo frames.");
      }
      throw new Error("Provider is not started.");
    },
  };
}

function createJetsonPreviewBridgeProvider() {
  let started = false;
  let frameIndex = 0;
  const baseFrameBytes = Buffer.from("jetson-preview-provider-frame", "utf8");
  const baseTimestampMs = 1710201600000;
  const status = {
    providerType: "camera",
    providerDisplayName: "Jetson Preview Bridge Provider",
    state: "idle",
    detailText: "Idle",
    lastError: undefined,
    backendType: "jetson",
    backendDisplayName: "Jetson Runtime Preview Bridge Backend",
    backendState: "running",
    lastCaptureTimestampMs: undefined,
    lastCaptureError: undefined,
    leftDevice: "/dev/video0",
    rightDevice: "/dev/video1",
    capturesAttempted: 0,
    capturesSucceeded: 0,
    capturesFailed: 0,
    lastSuccessfulCaptureTime: undefined,
    lastCaptureDurationMs: undefined,
    averageCaptureDurationMs: undefined,
    effectiveFrameIntervalMs: 500,
    consecutiveFailureCount: 0,
    startupValidated: true,
    gstLaunchPath: "gst-launch-1.0",
    captureHealthState: "healthy",
    captureRetryCount: 0,
    captureRetryDelayMs: 0,
    recentRetryAttempts: 0,
    currentRetryAttempt: 0,
    transientFailureCount: 0,
    recoveryCount: 0,
    lastRecoveryTime: undefined,
    lastTerminalFailureTime: undefined,
    recentCaptureEvents: [],
    telemetryUpdatedAtMs: Date.now(),
    bridgeMode: "jetson_runtime_preview_bridge",
    frameSourceMode: "camera",
    frameSourceName: "jetson_runtime_preview",
    runtimeProfileName: "headset_preview_720p60",
    runtimeProfileType: "operational",
    availableProfileNames: ["headset_preview_720p60", "low_latency_720p60"],
    inputWidth: 1280,
    inputHeight: 720,
    outputWidth: 2560,
    outputHeight: 720,
    width: 1280,
    height: 720,
    outputMode: "fakesink",
    effectiveFps: 60,
    preflightOverallStatus: "pass",
    preflightPassCount: 14,
    preflightWarnCount: 0,
    preflightFailCount: 0,
    preflightCriticalFailCount: 0,
  };

  return {
    async start() {
      started = true;
      status.state = "running";
      status.detailText = "Jetson preview live.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    async stop() {
      started = false;
      status.state = "stopped";
      status.detailText = "Jetson preview bridge stopped.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    getStatus() {
      return { ...status };
    },
    shouldAutoSendFrames() {
      return true;
    },
    async handleControlCommand() {
      return {
        handled: false,
      };
    },
    async getNextStereoFrame() {
      if (!started) {
        throw new Error("Provider is not started.");
      }

      frameIndex += 1;
      const timestampMs = baseTimestampMs + (frameIndex - 1) * 16;
      status.capturesAttempted = frameIndex;
      status.capturesSucceeded = frameIndex;
      status.lastCaptureTimestampMs = timestampMs;
      status.lastSuccessfulCaptureTime = timestampMs;
      status.detailText = "Jetson preview live.";
      status.telemetryUpdatedAtMs = timestampMs;
      const providerFrame = createProviderFrame(frameIndex, timestampMs, baseFrameBytes);
      providerFrame.extras = {
        ...providerFrame.extras,
        timingDebugEnabled: true,
        previewTimingDebugEnabled: true,
        capturePtsMs: timestampMs - 20,
        previewCapturePtsMs: timestampMs - 20,
        previewReceivedMs: timestampMs,
      };
      return providerFrame;
    },
  };
}

function createInitialFrameStallPreviewProvider() {
  let started = false;
  let releasePendingCapture;
  const status = {
    providerType: "camera",
    providerDisplayName: "Initial Frame Stall Preview Provider",
    state: "idle",
    detailText: "Idle",
    lastError: undefined,
    backendType: "jetson",
    backendDisplayName: "Jetson Runtime Preview Bridge Backend",
    backendState: "running",
    lastCaptureTimestampMs: undefined,
    lastCaptureError: undefined,
    leftDevice: "/dev/video0",
    rightDevice: "/dev/video1",
    capturesAttempted: 0,
    capturesSucceeded: 0,
    capturesFailed: 0,
    lastSuccessfulCaptureTime: undefined,
    lastCaptureDurationMs: undefined,
    averageCaptureDurationMs: undefined,
    effectiveFrameIntervalMs: 500,
    consecutiveFailureCount: 0,
    startupValidated: true,
    gstLaunchPath: "gst-launch-1.0",
    captureHealthState: "healthy",
    captureRetryCount: 0,
    captureRetryDelayMs: 0,
    recentRetryAttempts: 0,
    currentRetryAttempt: 0,
    transientFailureCount: 0,
    recoveryCount: 0,
    lastRecoveryTime: undefined,
    lastTerminalFailureTime: undefined,
    recentCaptureEvents: [],
    telemetryUpdatedAtMs: Date.now(),
    bridgeMode: "jetson_runtime_preview_bridge",
    frameSourceMode: "camera",
    frameSourceName: "jetson_runtime_preview",
    runtimeProfileName: "headset_preview_720p60",
    runtimeProfileType: "operational",
    availableProfileNames: ["headset_preview_720p60", "low_latency_720p60"],
    inputWidth: 1280,
    inputHeight: 720,
    outputWidth: 2560,
    outputHeight: 720,
    width: 1280,
    height: 720,
    outputMode: "fakesink",
    effectiveFps: 60,
    preflightOverallStatus: "pass",
    preflightPassCount: 14,
    preflightWarnCount: 0,
    preflightFailCount: 0,
    preflightCriticalFailCount: 0,
  };

  return {
    async start() {
      started = true;
      status.state = "running";
      status.detailText = "Jetson preview waiting for first frame.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    async stop() {
      started = false;
      status.state = "stopped";
      status.detailText = "Jetson preview bridge stopped.";
      status.telemetryUpdatedAtMs = Date.now();
      releasePendingCapture?.();
      releasePendingCapture = undefined;
    },
    getStatus() {
      return { ...status };
    },
    shouldAutoSendFrames() {
      return true;
    },
    async handleControlCommand() {
      return {
        handled: false,
      };
    },
    async getNextStereoFrame() {
      if (!started) {
        throw new Error("Provider is not started.");
      }

      status.capturesAttempted += 1;
      status.telemetryUpdatedAtMs = Date.now();
      await new Promise((resolve) => {
        releasePendingCapture = resolve;
      });
      releasePendingCapture = undefined;

      if (!started) {
        throw new Error("Provider is not started.");
      }

      throw new Error("Initial frame stall preview provider should stop before emitting.");
    },
  };
}

function createSlowStartPreviewProvider() {
  let started = false;
  let releasePendingStart;
  const status = {
    providerType: "camera",
    providerDisplayName: "Slow Start Preview Provider",
    state: "idle",
    detailText: "Idle",
    lastError: undefined,
    backendType: "jetson",
    backendDisplayName: "Jetson Runtime Preview Bridge Backend",
    backendState: "running",
    lastCaptureTimestampMs: undefined,
    lastCaptureError: undefined,
    leftDevice: "/dev/video0",
    rightDevice: "/dev/video1",
    capturesAttempted: 0,
    capturesSucceeded: 0,
    capturesFailed: 0,
    lastSuccessfulCaptureTime: undefined,
    lastCaptureDurationMs: undefined,
    averageCaptureDurationMs: undefined,
    effectiveFrameIntervalMs: 500,
    consecutiveFailureCount: 0,
    startupValidated: true,
    gstLaunchPath: "gst-launch-1.0",
    captureHealthState: "healthy",
    captureRetryCount: 0,
    captureRetryDelayMs: 0,
    recentRetryAttempts: 0,
    currentRetryAttempt: 0,
    transientFailureCount: 0,
    recoveryCount: 0,
    lastRecoveryTime: undefined,
    lastTerminalFailureTime: undefined,
    recentCaptureEvents: [],
    telemetryUpdatedAtMs: Date.now(),
    bridgeMode: "jetson_runtime_preview_bridge",
    frameSourceMode: "camera",
    frameSourceName: "jetson_runtime_preview",
    runtimeProfileName: "headset_preview_720p60",
    runtimeProfileType: "operational",
    availableProfileNames: ["headset_preview_720p60", "low_latency_720p60"],
    inputWidth: 1280,
    inputHeight: 720,
    outputWidth: 2560,
    outputHeight: 720,
    width: 1280,
    height: 720,
    outputMode: "fakesink",
    effectiveFps: 60,
    preflightOverallStatus: "pass",
    preflightPassCount: 14,
    preflightWarnCount: 0,
    preflightFailCount: 0,
    preflightCriticalFailCount: 0,
  };

  return {
    async start() {
      started = true;
      status.state = "starting";
      status.detailText = "Jetson preview starting.";
      status.telemetryUpdatedAtMs = Date.now();
      await new Promise((resolve) => {
        releasePendingStart = resolve;
      });
      releasePendingStart = undefined;
      if (!started) {
        return;
      }
      status.state = "running";
      status.detailText = "Jetson preview live.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    async stop() {
      started = false;
      status.state = "stopped";
      status.detailText = "Jetson preview bridge stopped.";
      status.telemetryUpdatedAtMs = Date.now();
      releasePendingStart?.();
      releasePendingStart = undefined;
    },
    getStatus() {
      return { ...status };
    },
    shouldAutoSendFrames() {
      return true;
    },
    async handleControlCommand() {
      return {
        handled: false,
      };
    },
    async getNextStereoFrame() {
      throw new Error("Slow start preview provider should not emit frames.");
    },
  };
}

function createWarmReconnectPreviewProvider(options = {}) {
  const startDelayMs =
    typeof options.startDelayMs === "number" && Number.isFinite(options.startDelayMs)
      ? Math.max(0, Math.round(options.startDelayMs))
      : 0;
  const firstFrameDelayMs =
    typeof options.firstFrameDelayMs === "number" && Number.isFinite(options.firstFrameDelayMs)
      ? Math.max(0, Math.round(options.firstFrameDelayMs))
      : 450;
  let started = false;
  let frameIndex = 0;
  let startCount = 0;
  let stopCount = 0;
  let firstFrameReadyAtMs;
  const baseFrameBytes = Buffer.from("warm-reconnect-preview-provider-frame", "utf8");
  const baseTimestampMs = 1710201600000;
  const status = {
    providerType: "camera",
    providerDisplayName: "Warm Reconnect Preview Provider",
    state: "idle",
    detailText: "Idle",
    lastError: undefined,
    backendType: "jetson",
    backendDisplayName: "Jetson Runtime Preview Bridge Backend",
    backendState: "running",
    lastCaptureTimestampMs: undefined,
    lastCaptureError: undefined,
    leftDevice: "/dev/video0",
    rightDevice: "/dev/video1",
    capturesAttempted: 0,
    capturesSucceeded: 0,
    capturesFailed: 0,
    lastSuccessfulCaptureTime: undefined,
    lastCaptureDurationMs: undefined,
    averageCaptureDurationMs: undefined,
    effectiveFrameIntervalMs: 16,
    consecutiveFailureCount: 0,
    startupValidated: true,
    gstLaunchPath: "gst-launch-1.0",
    captureHealthState: "healthy",
    captureRetryCount: 0,
    captureRetryDelayMs: 0,
    recentRetryAttempts: 0,
    currentRetryAttempt: 0,
    transientFailureCount: 0,
    recoveryCount: 0,
    lastRecoveryTime: undefined,
    lastTerminalFailureTime: undefined,
    recentCaptureEvents: [],
    telemetryUpdatedAtMs: Date.now(),
    bridgeMode: "jetson_runtime_preview_bridge",
    frameSourceMode: "camera",
    frameSourceName: "jetson_runtime_preview",
    runtimeProfileName: "headset_preview_720p60",
    runtimeProfileType: "operational",
    availableProfileNames: ["headset_preview_720p60", "low_latency_720p60"],
    inputWidth: 1280,
    inputHeight: 720,
    outputWidth: 2560,
    outputHeight: 720,
    width: 1280,
    height: 720,
    outputMode: "fakesink",
    effectiveFps: 60,
    preflightOverallStatus: "pass",
    preflightPassCount: 14,
    preflightWarnCount: 0,
    preflightFailCount: 0,
    preflightCriticalFailCount: 0,
  };

  return {
    async start() {
      started = true;
      startCount += 1;
      status.state = startDelayMs > 0 ? "starting" : "running";
      status.detailText =
        startDelayMs > 0
          ? "Jetson preview starting for reconnect reuse."
          : "Jetson preview warming for reconnect reuse.";
      status.telemetryUpdatedAtMs = Date.now();
      if (startDelayMs > 0) {
        await new Promise((resolve) => {
          setTimeout(resolve, startDelayMs);
        });
      }
      if (!started) {
        return;
      }
      if (firstFrameReadyAtMs === undefined) {
        firstFrameReadyAtMs = Date.now() + firstFrameDelayMs;
      }
      status.state = "running";
      status.detailText = "Jetson preview warming for reconnect reuse.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    async stop() {
      started = false;
      stopCount += 1;
      status.state = "stopped";
      status.detailText = "Jetson preview bridge stopped.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    getStatus() {
      return { ...status };
    },
    shouldAutoSendFrames() {
      return true;
    },
    async handleControlCommand() {
      return {
        handled: false,
      };
    },
    async getNextStereoFrame() {
      if (!started) {
        throw new Error("Provider is not started.");
      }

      status.capturesAttempted += 1;
      status.telemetryUpdatedAtMs = Date.now();
      if (frameIndex === 0 && typeof firstFrameReadyAtMs === "number") {
        const waitMs = firstFrameReadyAtMs - Date.now();
        if (waitMs > 0) {
          await new Promise((resolve) => {
            setTimeout(resolve, waitMs);
          });
        }
      }

      if (!started) {
        throw new Error("Provider is not started.");
      }

      frameIndex += 1;
      const timestampMs = baseTimestampMs + (frameIndex - 1) * 16;
      status.capturesSucceeded = frameIndex;
      status.lastCaptureTimestampMs = timestampMs;
      status.lastSuccessfulCaptureTime = timestampMs;
      status.detailText = "Jetson preview live.";
      status.telemetryUpdatedAtMs = timestampMs;
      const providerFrame = createProviderFrame(frameIndex, timestampMs, baseFrameBytes);
      providerFrame.extras = {
        ...providerFrame.extras,
        timingDebugEnabled: true,
        previewTimingDebugEnabled: true,
        capturePtsMs: timestampMs - 20,
        previewCapturePtsMs: timestampMs - 20,
        previewReceivedMs: timestampMs,
      };
      return providerFrame;
    },
    getStartCount() {
      return startCount;
    },
    getStopCount() {
      return stopCount;
    },
  };
}

function createDisconnectRaceProvider() {
  let started = false;
  let frameIndex = 0;
  let releasePendingCapture;
  let secondCaptureStartedResolve;
  const secondCaptureStarted = new Promise((resolve) => {
    secondCaptureStartedResolve = resolve;
  });
  const baseFrameBytes = Buffer.from("disconnect-race-provider-frame", "utf8");
  const status = {
    providerType: "camera",
    providerDisplayName: "Disconnect Race Provider",
    state: "idle",
    detailText: "Idle",
    lastError: undefined,
    backendType: "gstreamer",
    backendDisplayName: "Stubbed GStreamer Backend",
    backendState: "running",
    lastCaptureTimestampMs: undefined,
    lastCaptureError: undefined,
    leftDevice: "/dev/video0",
    rightDevice: "/dev/video1",
    capturesAttempted: 0,
    capturesSucceeded: 0,
    capturesFailed: 0,
    lastSuccessfulCaptureTime: undefined,
    lastCaptureDurationMs: undefined,
    averageCaptureDurationMs: undefined,
    effectiveFrameIntervalMs: 10,
    consecutiveFailureCount: 0,
    startupValidated: true,
    gstLaunchPath: "/usr/bin/gst-launch-1.0",
    captureHealthState: "healthy",
    captureRetryCount: 0,
    captureRetryDelayMs: 0,
    recentRetryAttempts: 0,
    currentRetryAttempt: 0,
    transientFailureCount: 0,
    recoveryCount: 0,
    lastRecoveryTime: undefined,
    lastTerminalFailureTime: undefined,
    recentCaptureEvents: [],
    telemetryUpdatedAtMs: Date.now(),
  };

  const recordSuccessfulCapture = () => {
    const timestampMs = Date.now();
    status.capturesAttempted = frameIndex;
    status.capturesSucceeded = frameIndex;
    status.lastSuccessfulCaptureTime = timestampMs;
    status.lastCaptureTimestampMs = timestampMs;
    status.lastFrameIndex = frameIndex;
    status.lastFrameTimestampMs = timestampMs;
    status.lastCaptureDurationMs = 10;
    status.averageCaptureDurationMs = 10;
    status.detailText = "Captured clean frame.";
    status.lastError = undefined;
    status.lastCaptureError = undefined;
    status.telemetryUpdatedAtMs = timestampMs;
    return createProviderFrame(frameIndex, timestampMs, baseFrameBytes);
  };

  return {
    async start() {
      started = true;
      status.state = "running";
      status.detailText = "Disconnect race provider running.";
      status.telemetryUpdatedAtMs = Date.now();
    },
    async stop() {
      started = false;
      status.state = "stopped";
      status.detailText = "Stopped.";
      status.telemetryUpdatedAtMs = Date.now();
      releasePendingCapture?.();
      releasePendingCapture = undefined;
    },
    getStatus() {
      return { ...status };
    },
    async getNextStereoFrame() {
      if (!started) {
        throw new Error("Provider is not started.");
      }

      frameIndex += 1;
      if (frameIndex === 1) {
        return recordSuccessfulCapture();
      }

      secondCaptureStartedResolve?.();
      secondCaptureStartedResolve = undefined;
      await new Promise((resolve) => {
        releasePendingCapture = resolve;
      });
      releasePendingCapture = undefined;

      if (!started) {
        throw new Error("Provider is not started.");
      }

      return recordSuccessfulCapture();
    },
    waitForSecondCaptureStarted() {
      return secondCaptureStarted;
    },
  };
}

function createProviderFrame(frameIndex, timestampMs, baseFrameBytes) {
  return {
    frameIndex,
    timestampMs,
    providerType: "camera",
    overlayLabel: `Frame ${frameIndex}`,
    tags: ["camera-provider", "test"],
    extras: {
      providerType: "camera",
      captureBackend: "gstreamer",
      leftCameraDevice: "/dev/video0",
      rightCameraDevice: "/dev/video1",
    },
    left: {
      bytes: baseFrameBytes,
      mimeType: "image/jpeg",
      byteSize: baseFrameBytes.byteLength,
      sourceLabel: "left.jpg",
      width: 640,
      height: 360,
      title: "Left",
      markerText: "LEFT",
      backgroundHex: "#0f385d",
      accentHex: "#9ee6ff",
      metadata: {
        eye: "left",
      },
    },
    right: {
      bytes: baseFrameBytes,
      mimeType: "image/jpeg",
      byteSize: baseFrameBytes.byteLength,
      sourceLabel: "right.jpg",
      width: 640,
      height: 360,
      title: "Right",
      markerText: "RIGHT",
      backgroundHex: "#46185d",
      accentHex: "#f0c8ff",
      metadata: {
        eye: "right",
      },
    },
  };
}

async function waitForServerListening(server) {
  if (server.address()) {
    return;
  }

  await new Promise((resolve, reject) => {
    server.once("listening", resolve);
    server.once("error", reject);
  });
}

async function waitFor(predicate, timeoutMs) {
  const startedAt = Date.now();
  while (!predicate()) {
    if (Date.now() - startedAt > timeoutMs) {
      throw new Error(`Timed out after ${timeoutMs}ms waiting for condition.`);
    }

    await new Promise((resolve) => {
      setTimeout(resolve, 25);
    });
  }
}

async function closeServer(server) {
  await new Promise((resolve, reject) => {
    server.close((error) => {
      if (error) {
        reject(error);
        return;
      }

      resolve(undefined);
    });
  });
}

function getClientLocalPort(socket) {
  const localPort = socket?._socket?.localPort;
  if (typeof localPort !== "number") {
    throw new Error("Expected an opened client socket with a local port.");
  }

  return localPort;
}

function getMaxAttemptsForClient(logLines, remoteLabel) {
  return logLines.reduce((maxAttempts, line) => {
    if (!line.includes(`[sender-health] client=${remoteLabel} `)) {
      return maxAttempts;
    }

    const attemptsMatch = line.match(/\battempts=(\d+)\b/);
    if (!attemptsMatch) {
      return maxAttempts;
    }

    return Math.max(maxAttempts, Number.parseInt(attemptsMatch[1], 10));
  }, 0);
}

async function startMockThermalService() {
  const statusPayload = createMockThermalStatusPayload();
  const rawFrameBuffer = createMockThermalRawFrameBuffer({
    width: 256,
    height: 192,
    targets: statusPayload.hotTargets.targets,
  });
  const server = http.createServer((request, response) => {
    if (request.url === "/status.json") {
      const body = Buffer.from(JSON.stringify(statusPayload), "utf8");
      response.writeHead(200, {
        "Content-Type": "application/json",
        "Content-Length": String(body.byteLength),
      });
      response.end(body);
      return;
    }

    if (request.url === "/thermal_raw/latest.bin") {
      response.writeHead(200, {
        "Content-Type": "application/octet-stream",
        "Content-Length": String(rawFrameBuffer.byteLength),
        "X-Thermal-Frame-Index": "42",
        "X-Thermal-Timestamp-Ms": "1710000000123",
        "X-Thermal-Raw-Width": "256",
        "X-Thermal-Raw-Height": "192",
        "X-Thermal-Min-Celsius": "21.5",
        "X-Thermal-Max-Celsius": "45.5",
      });
      response.end(rawFrameBuffer);
      return;
    }

    response.writeHead(404);
    response.end();
  });
  await new Promise((resolve, reject) => {
    server.listen(0, "127.0.0.1", () => resolve(undefined));
    server.once("error", reject);
  });
  const address = server.address();
  if (!address || typeof address === "string") {
    throw new Error("Expected a TCP thermal service address.");
  }
  return {
    server,
    baseUrl: `http://127.0.0.1:${address.port}`,
  };
}

function createMockThermalStatusPayload() {
  return {
    ok: true,
    healthState: "streaming",
    source: {
      selectedPalette: "grayscale",
    },
    frame: {
      frameIndex: 42,
      timestampMs: 1710000000123,
      captureFpsObserved: 25,
      rawWidth: 256,
      rawHeight: 192,
    },
    hotTargets: {
      method: "warm_emphasis_threshold_connected_components",
      imageWidth: 256,
      imageHeight: 192,
      targetCount: 2,
      targets: [
        {
          id: 1,
          x: 50,
          y: 60,
          w: 28,
          h: 24,
          area: 672,
          peak: 0.96,
          average: 0.88,
          score: 610.5,
          centerX: 64,
          centerY: 72,
          stableFrames: 4,
        },
        {
          id: 2,
          x: 170,
          y: 100,
          w: 32,
          h: 28,
          area: 896,
          peak: 0.92,
          average: 0.81,
          score: 702.2,
          centerX: 186,
          centerY: 114,
          stableFrames: 3,
        },
      ],
    },
  };
}

function createMockThermalRawFrameBuffer(options) {
  const { width, height, targets } = options;
  const baselineWord = celsiusToRawWord(21.5);
  const warmWord = celsiusToRawWord(45.5);
  const rawWords = new Uint16Array(width * height);
  rawWords.fill(baselineWord);
  for (const target of targets) {
    const centerX = Math.max(0, Math.min(width - 1, Math.round(target.centerX)));
    const centerY = Math.max(0, Math.min(height - 1, Math.round(target.centerY)));
    rawWords[(centerY * width) + centerX] = warmWord;
  }
  return Buffer.from(rawWords.buffer);
}

function celsiusToRawWord(temperatureCelsius) {
  return Math.round((temperatureCelsius + 273.15) * 64);
}

async function closeHttpServer(server) {
  await new Promise((resolve, reject) => {
    server.close((error) => {
      if (error) {
        reject(error);
        return;
      }
      resolve(undefined);
    });
  });
}
