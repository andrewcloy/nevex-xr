import { describe, expect, it } from "vitest";
import { PlaceholderViewerSurface } from "./viewer_surface";

describe("PlaceholderViewerSurface", () => {
  it("skips redundant presentation updates", async () => {
    const viewerSurface = new PlaceholderViewerSurface();
    const snapshots = [viewerSurface.getSnapshot()];
    const unsubscribe = viewerSurface.subscribe((snapshot) => {
      snapshots.push(snapshot);
    });

    await viewerSurface.initialize();
    const snapshotAfterInitialize = viewerSurface.getSnapshot();
    const emissionsAfterInitialize = snapshots.length;

    viewerSurface.setPresentationOptions({
      brightness: snapshotAfterInitialize.presentation.brightness,
      overlayEnabled: snapshotAfterInitialize.presentation.overlayEnabled,
      thermalOverlayMode: snapshotAfterInitialize.presentation.thermalOverlayMode,
    });

    expect(snapshots).toHaveLength(emissionsAfterInitialize);

    viewerSurface.setPresentationOptions({
      brightness: snapshotAfterInitialize.presentation.brightness + 0.1,
    });

    expect(snapshots).toHaveLength(emissionsAfterInitialize + 1);
    expect(viewerSurface.getSnapshot().presentation.brightness).toBeCloseTo(
      snapshotAfterInitialize.presentation.brightness + 0.1,
    );

    unsubscribe();
  });

  it("annotates presented frames with a local viewer timestamp", async () => {
    const viewerSurface = new PlaceholderViewerSurface();

    await viewerSurface.initialize();
    viewerSurface.presentFrame({
      frameId: 7,
      timestampMs: 1000,
      source: "live",
      metadata: {
        extras: {
          browserTransportReceivedAtMs: 999,
        },
      },
      left: {
        eye: "left",
        width: 1280,
        height: 720,
        format: "image",
      },
      right: {
        eye: "right",
        width: 1280,
        height: 720,
        format: "image",
      },
    });

    expect(
      viewerSurface.getSnapshot().currentFrame?.metadata?.extras?.viewerPresentedAtMs,
    ).toBeTypeOf("number");
    expect(
      viewerSurface.getSnapshot().currentFrame?.metadata?.extras
        ?.browserTransportReceivedAtMs,
    ).toBe(999);
  });
});
