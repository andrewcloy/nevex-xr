import { describe, expect, it } from "vitest";
import { createFrameProvider } from "./frame_provider_factory.mjs";

describe("createFrameProvider", () => {
  it("forwards Jetson preview bridge options to the camera provider", () => {
    const provider = createFrameProvider({
      provider: "camera",
      captureBackend: "jetson",
      fps: 1,
      cameraProfile: "default",
      leftCameraId: "0",
      rightCameraId: "1",
      leftCameraDevice: undefined,
      rightCameraDevice: undefined,
      captureWidth: 1920,
      captureHeight: 1080,
      captureTimeoutMs: 3000,
      captureJpegQuality: 85,
      captureWarmupFrames: 1,
      captureRetryCount: 2,
      captureRetryDelayMs: 500,
      faultInjectEveryNCaptures: 0,
      faultInjectFailureCount: 1,
      faultInjectMode: "transient",
      faultInjectStartAfterCaptures: 0,
      leftReplayDir: undefined,
      rightReplayDir: undefined,
      leftReplayFiles: [],
      rightReplayFiles: [],
      replayLoop: true,
      replayFpsMode: "fixed",
      replayTimeScale: 1,
      replayManifestPath: undefined,
      jetsonRuntimePythonBin: "python3",
      jetsonRuntimeAppPath: "/repo/jetson_runtime/app.py",
      jetsonRuntimeConfigPath: "/repo/jetson_runtime/config/camera_config.json",
      jetsonRuntimeWorkingDirectory: "/repo/jetson_runtime",
      jetsonRuntimeProfile: "headset_preview_720p60",
      jetsonPreviewEnabled: true,
      jetsonRunPreflightOnStart: true,
    });

    expect(provider.shouldAutoSendFrames()).toBe(true);
  });
});
