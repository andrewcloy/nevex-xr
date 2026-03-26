package com.nevex.xr.nativeapp.ui.overlay

import android.os.SystemClock
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.nevex.xr.nativeapp.ui.state.HeadsetControlMode
import com.nevex.xr.nativeapp.ui.state.HeadsetControlUiState
import com.nevex.xr.nativeapp.ui.theme.NevexAccent
import com.nevex.xr.nativeapp.ui.theme.NevexBorder
import com.nevex.xr.nativeapp.ui.theme.NevexPanel
import com.nevex.xr.nativeapp.ui.theme.NevexPanelStrong
import com.nevex.xr.nativeapp.ui.theme.NevexTextPrimary
import com.nevex.xr.nativeapp.ui.theme.NevexTextSecondary

data class HeadsetOperatorControlActions(
    val onToggleVisibility: () -> Unit,
    val onSetMode: (HeadsetControlMode) -> Unit,
    val onBrightnessChange: (Float) -> Unit,
    val onGainChange: (Float) -> Unit,
    val onEdgeThresholdChange: (Float) -> Unit,
    val onBrightnessStep: (Float) -> Unit,
    val onGainStep: (Float) -> Unit,
    val onEdgeThresholdStep: (Float) -> Unit,
    val onSnapshot: () -> Unit,
    val onToggleRecording: () -> Unit,
    val onResetUi: () -> Unit,
)

@Composable
fun HeadsetOperatorControlOverlay(
    uiState: HeadsetControlUiState,
    actions: HeadsetOperatorControlActions,
    modifier: Modifier = Modifier,
) {
    // Future hook point for public no-permission XR hand/gesture input:
    // invoke these same actions when a validated gesture adapter is available.
    val invokeWithCooldown = rememberHeadsetControlInvoker()

    Box(modifier = modifier.width(432.dp)) {
        AnimatedVisibility(
            visible = !uiState.visible,
            enter = fadeIn(),
            exit = fadeOut(),
        ) {
            Surface(
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { invokeWithCooldown(actions.onToggleVisibility) },
                color = NevexPanelStrong.copy(alpha = 0.90f),
                border = BorderStroke(1.dp, NevexBorder),
                shape = MaterialTheme.shapes.large,
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 18.dp, vertical = 14.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(
                        modifier = Modifier.weight(1f),
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        Text(
                            text = "CONTROL CLUSTER",
                            style = MaterialTheme.typography.labelLarge,
                            color = NevexTextPrimary,
                            fontWeight = FontWeight.SemiBold,
                        )
                        Text(
                            text = "${uiState.activeMode.label} | ${uiState.inputPath.label}",
                            style = MaterialTheme.typography.bodySmall,
                            color = NevexTextSecondary,
                        )
                    }
                    Text(
                        text = "OPEN",
                        style = MaterialTheme.typography.labelLarge,
                        color = NevexAccent,
                        fontWeight = FontWeight.Bold,
                    )
                }
            }
        }
        AnimatedVisibility(
            visible = uiState.visible,
            enter = fadeIn(),
            exit = fadeOut(),
        ) {
            Surface(
                modifier = Modifier.fillMaxWidth(),
                color = NevexPanelStrong.copy(alpha = 0.92f),
                border = BorderStroke(1.dp, NevexBorder),
                shape = MaterialTheme.shapes.large,
            ) {
                Column(
                    modifier = Modifier.padding(horizontal = 22.dp, vertical = 20.dp),
                    verticalArrangement = Arrangement.spacedBy(14.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(
                                text = "XR OPERATOR CONTROLS",
                                style = MaterialTheme.typography.titleMedium,
                                color = NevexTextPrimary,
                                fontWeight = FontWeight.SemiBold,
                            )
                            Text(
                                text = "Head aim to focus. Pinch/select to activate.",
                                style = MaterialTheme.typography.bodySmall,
                                color = NevexTextSecondary,
                            )
                        }
                        TextButton(onClick = { invokeWithCooldown(actions.onToggleVisibility) }) {
                            Text("Close")
                        }
                    }

                    HeadsetModeSelector(
                        activeMode = uiState.activeMode,
                        pendingMode = uiState.pendingMode,
                        onSelectMode = { mode ->
                            invokeWithCooldown { actions.onSetMode(mode) }
                        },
                    )

                    HeadsetTuningControl(
                        title = "Brightness",
                        value = uiState.brightness,
                        enabled = true,
                        onValueChange = actions.onBrightnessChange,
                        onStep = actions.onBrightnessStep,
                    )
                    HeadsetTuningControl(
                        title = "Gain",
                        value = uiState.gain,
                        enabled = true,
                        onValueChange = actions.onGainChange,
                        onStep = actions.onGainStep,
                    )
                    HeadsetTuningControl(
                        title = "Edge Threshold",
                        value = uiState.edgeThreshold,
                        enabled = uiState.activeMode == HeadsetControlMode.EdgeDetect,
                        onValueChange = actions.onEdgeThresholdChange,
                        onStep = actions.onEdgeThresholdStep,
                    )

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Button(
                            onClick = { invokeWithCooldown(actions.onSnapshot) },
                            modifier = Modifier
                                .weight(1f)
                                .heightIn(min = 56.dp),
                        ) {
                            Text("Snapshot")
                        }
                        OutlinedButton(
                            onClick = { invokeWithCooldown(actions.onToggleRecording) },
                            modifier = Modifier
                                .weight(1f)
                                .heightIn(min = 56.dp),
                        ) {
                            Text(if (uiState.recordingActive) "Stop REC" else "REC")
                        }
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(
                            modifier = Modifier.weight(1f),
                            verticalArrangement = Arrangement.spacedBy(2.dp),
                        ) {
                            Text(
                                text = "Last snapshot",
                                style = MaterialTheme.typography.labelMedium,
                                color = NevexTextSecondary,
                            )
                            Text(
                                text = uiState.snapshotStatusText,
                                style = MaterialTheme.typography.bodySmall,
                                color = NevexTextPrimary,
                            )
                        }
                        OutlinedButton(onClick = { invokeWithCooldown(actions.onResetUi) }) {
                            Text("Reset UI")
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun HeadsetModeSelector(
    activeMode: HeadsetControlMode,
    pendingMode: HeadsetControlMode?,
    onSelectMode: (HeadsetControlMode) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            text = "Mode",
            style = MaterialTheme.typography.labelLarge,
            color = NevexTextSecondary,
        )
        val firstRowModes = listOf(
            HeadsetControlMode.Normal,
            HeadsetControlMode.EdgeDetect,
        )
        val secondRowModes = listOf(
            HeadsetControlMode.ThermalOverlay,
            HeadsetControlMode.ThermalOnly,
        )
        ModeRow(
            modes = firstRowModes,
            activeMode = activeMode,
            pendingMode = pendingMode,
            onSelectMode = onSelectMode,
        )
        ModeRow(
            modes = secondRowModes,
            activeMode = activeMode,
            pendingMode = pendingMode,
            onSelectMode = onSelectMode,
        )
    }
}

@Composable
private fun ModeRow(
    modes: List<HeadsetControlMode>,
    activeMode: HeadsetControlMode,
    pendingMode: HeadsetControlMode?,
    onSelectMode: (HeadsetControlMode) -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        modes.forEach { mode ->
            val selected = activeMode == mode
            val pending = pendingMode == mode && !selected
            Surface(
                modifier = Modifier
                    .weight(1f)
                    .clickable(enabled = !selected && !pending) { onSelectMode(mode) },
                color = if (selected) {
                    NevexAccent.copy(alpha = 0.20f)
                } else if (pending) {
                    NevexAccent.copy(alpha = 0.10f)
                } else {
                    NevexPanel.copy(alpha = 0.76f)
                },
                border = BorderStroke(1.dp, if (selected || pending) NevexAccent else NevexBorder),
                shape = MaterialTheme.shapes.medium,
            ) {
                Column(
                    modifier = Modifier
                        .heightIn(min = 92.dp)
                        .padding(horizontal = 14.dp, vertical = 12.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(
                        text = mode.label,
                        style = MaterialTheme.typography.labelLarge,
                        color = NevexTextPrimary,
                        fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium,
                    )
                    Text(
                        text = mode.detailText,
                        style = MaterialTheme.typography.bodySmall,
                        color = NevexTextSecondary,
                    )
                }
            }
        }
    }
}

@Composable
private fun HeadsetTuningControl(
    title: String,
    value: Float,
    enabled: Boolean,
    onValueChange: (Float) -> Unit,
    onStep: (Float) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = title,
                style = MaterialTheme.typography.labelLarge,
                color = if (enabled) NevexTextPrimary else NevexTextSecondary,
            )
            Text(
                text = "${(value * 100f).toInt()}%",
                style = MaterialTheme.typography.bodySmall,
                color = NevexTextSecondary,
            )
        }
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            OutlinedButton(
                enabled = enabled,
                onClick = { onStep(-0.05f) },
                modifier = Modifier.size(width = 72.dp, height = 56.dp),
            ) {
                Text("-")
            }
            Slider(
                value = value,
                enabled = enabled,
                onValueChange = onValueChange,
                modifier = Modifier.weight(1f),
            )
            OutlinedButton(
                enabled = enabled,
                onClick = { onStep(0.05f) },
                modifier = Modifier.size(width = 72.dp, height = 56.dp),
            ) {
                Text("+")
            }
        }
    }
}

@Composable
private fun rememberHeadsetControlInvoker(
    cooldownMs: Long = 280L,
): (((() -> Unit)) -> Unit) {
    var lastInvocationAtMs by remember { mutableLongStateOf(0L) }
    return { action: () -> Unit ->
        val now = SystemClock.elapsedRealtime()
        if (now - lastInvocationAtMs >= cooldownMs) {
            lastInvocationAtMs = now
            action()
        }
    }
}
