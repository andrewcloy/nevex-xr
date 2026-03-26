package com.nevex.xr.nativeapp.ui.state

enum class HeadsetControlMode(
    val label: String,
    val detailText: String,
) {
    Normal(
        label = "Normal",
        detailText = "Trusted live visible feed.",
    ),
    EdgeDetect(
        label = "Edge Detect",
        detailText = "High-contrast visible feed with structural outlines.",
    ),
    ThermalOverlay(
        label = "Thermal Overlay",
        detailText = "Blend live thermal over visible.",
    ),
    ThermalOnly(
        label = "Thermal Only",
        detailText = "Thermal layer only.",
    ),
}

enum class HeadsetInputPath(
    val label: String,
) {
    SystemFocusSelect("System focus/select"),
    FutureXrGestureHook("Future XR gesture hook"),
}

data class HeadsetControlUiState(
    val visible: Boolean = false,
    val activeMode: HeadsetControlMode = HeadsetControlMode.Normal,
    val pendingMode: HeadsetControlMode? = null,
    val brightness: Float = 0.55f,
    val gain: Float = 0.50f,
    val edgeThreshold: Float = 0.72f,
    val inputPath: HeadsetInputPath = HeadsetInputPath.SystemFocusSelect,
    val recordingActive: Boolean = false,
    val snapshotStatusText: String = "No snapshot yet",
)
