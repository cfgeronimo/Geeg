package app.geeg.call

import android.Manifest
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import app.geeg.providers.ChatMessage
import android.content.pm.PackageManager
import android.view.WindowManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.geeg.R

/** The live call: asks for the microphone, keeps the screen on, and ends when left. */
@Composable
fun CallRoute(viewModel: CallViewModel, onEnd: () -> Unit) {
    val context = LocalContext.current
    val state by viewModel.state.collectAsStateWithLifecycle()
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) viewModel.start()
    }
    LaunchedEffect(Unit) {
        val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        if (granted) viewModel.start() else permission.launch(Manifest.permission.RECORD_AUDIO)
    }
    val activity = context as? android.app.Activity
    DisposableEffect(Unit) {
        activity?.window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        onDispose {
            activity?.window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            viewModel.end()
        }
    }
    CallScreen(
        state,
        onEnd = {
            viewModel.end()
            onEnd()
        },
        onKokoro = viewModel::useKokoro,
        onSoniqo = viewModel::useSoniqo,
        onPause = viewModel::pause,
        onResume = viewModel::resume,
        onRetry = viewModel::retry,
    )
}

@Composable
fun CallScreen(
    state: CallUiState,
    onEnd: () -> Unit,
    onKokoro: (Boolean) -> Unit = {},
    onSoniqo: (Boolean) -> Unit = {},
    onPause: () -> Unit = {},
    onResume: () -> Unit = {},
    onRetry: () -> Unit = {},
) {
    val call = state.call
    val listState = rememberLazyListState()
    val live = liveItems(state)
    LaunchedEffect(call.lines.size, call.said.length, call.phase, call.heard) {
        val last = call.lines.size + live.size
        if (last > 0) listState.animateScrollToItem(last - 1)
    }
    // A Surface gives the text its light-on-dark colour, and the bars' padding keeps the pill clear of the status bar.
    androidx.compose.material3.Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
    Column(
        Modifier
            .fillMaxSize()
            .systemBarsPadding()
            .padding(horizontal = 16.dp, vertical = 12.dp),
    ) {
        StatusPill(state)
        Spacer(Modifier.height(12.dp))
        LazyColumn(
            state = listState,
            modifier = Modifier.weight(1f).fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            items(call.lines.size) { i -> TranscriptLine(call.lines[i]) }
            items(live.size) { i -> live[i]() }
            if (call.canRetry && !call.paused && call.phase == CallPhase.LISTENING) {
                item {
                    androidx.compose.material3.AssistChip(
                        onClick = onRetry,
                        label = { Text(stringResource(R.string.call_try_again)) },
                    )
                }
            }
        }
        Spacer(Modifier.height(12.dp))
        // Which hearing the next call uses: Geeg's own or speech-android's (PR 3's hearing test picks the default).
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
            Text(
                stringResource(R.string.call_soniqo),
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.weight(1f),
            )
            Switch(checked = state.soniqo, onCheckedChange = onSoniqo)
        }
        Spacer(Modifier.height(8.dp))
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
            if (state.active) {
                // Pause stops Geeg talking and listening; Resume (▶) carries on.
                androidx.compose.material3.FilledTonalButton(
                    onClick = if (call.paused) onResume else onPause,
                    modifier = Modifier.heightIn(min = 56.dp),
                ) {
                    if (call.paused) {
                        androidx.compose.material3.Icon(
                            androidx.compose.material.icons.Icons.Filled.PlayArrow,
                            contentDescription = null,
                        )
                    } else {
                        PauseGlyph()
                    }
                    Spacer(Modifier.width(8.dp))
                    Text(stringResource(if (call.paused) R.string.call_resume else R.string.call_pause))
                }
                Spacer(Modifier.width(12.dp))
            }
            if (state.kokoroAvailable) {
                Text(
                    stringResource(R.string.call_kokoro),
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.weight(1f),
                )
                Switch(checked = state.kokoro, onCheckedChange = onKokoro)
                Spacer(Modifier.width(12.dp))
            } else {
                Spacer(Modifier.weight(1f))
            }
            Button(
                onClick = onEnd,
                colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
                modifier = Modifier.heightIn(min = 56.dp),
            ) { Text(stringResource(R.string.call_end)) }
        }
    }
    }
}

/** What is happening right now, after the finished lines: cfg's words as they come, "Thinking", Geeg's words as spoken. */
private fun liveItems(state: CallUiState): List<@Composable () -> Unit> {
    val call = state.call
    val out = ArrayList<@Composable () -> Unit>()
    val lastUser = call.lines.lastOrNull { it.role == ChatMessage.Role.USER }?.text
    when (call.phase) {
        CallPhase.LISTENING -> {
            if (call.lines.isEmpty() && call.said.isNotEmpty()) out += { GeegLine(call.said) }
            if (call.heard.isNotEmpty() && call.heard != lastUser) out += { UserLine(call.heard, partial = true) }
        }
        CallPhase.THINKING -> out += { ThinkingLine(call.step) }
        CallPhase.SPEAKING -> out += { if (call.said.isEmpty()) ThinkingLine(call.step) else GeegLine(call.said) }
    }
    return out
}

@Composable
private fun StatusPill(state: CallUiState) {
    val text = when {
        state.problem != null -> state.problem
        !state.active -> stringResource(R.string.call_starting)
        state.call.paused -> stringResource(R.string.call_paused)
        state.call.phase == CallPhase.LISTENING -> stringResource(R.string.call_listening)
        // Before the first word of an answer the transcript shows "Thinking", so the pill says it too.
        state.call.phase == CallPhase.THINKING || state.call.said.isEmpty() -> stringResource(R.string.call_thinking)
        else -> stringResource(R.string.call_speaking)
    }
    val pulse = rememberInfiniteTransition(label = "pulse")
    val alpha by pulse.animateFloat(
        initialValue = 0.35f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(tween(700), RepeatMode.Reverse),
        label = "dot",
    )
    val color = when (state.call.phase) {
        CallPhase.LISTENING -> MaterialTheme.colorScheme.primary
        CallPhase.THINKING -> MaterialTheme.colorScheme.tertiary
        CallPhase.SPEAKING -> if (state.call.said.isEmpty()) MaterialTheme.colorScheme.tertiary else MaterialTheme.colorScheme.secondary
    }
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = Modifier
            .clip(RoundedCornerShape(50))
            .background(MaterialTheme.colorScheme.surfaceVariant)
            .padding(horizontal = 14.dp, vertical = 8.dp)
            .semantics { liveRegion = LiveRegionMode.Polite },
    ) {
        Box(Modifier.size(10.dp).alpha(if (state.problem == null) alpha else 1f).clip(CircleShape).background(color))
        Spacer(Modifier.width(10.dp))
        Text(text, style = MaterialTheme.typography.titleSmall)
    }
}

@Composable
private fun TranscriptLine(message: ChatMessage) =
    if (message.role == ChatMessage.Role.USER) UserLine(message.text, partial = false) else GeegLine(message.text)

@Composable
private fun UserLine(text: String, partial: Boolean) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
        Text(
            text,
            color = if (partial) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onPrimaryContainer,
            modifier = Modifier
                .widthIn(max = 300.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(if (partial) MaterialTheme.colorScheme.surfaceVariant else MaterialTheme.colorScheme.primaryContainer)
                .padding(horizontal = 14.dp, vertical = 10.dp),
        )
    }
}

@Composable
private fun GeegLine(text: String) {
    Text(text, fontFamily = FontFamily.Serif, style = MaterialTheme.typography.bodyLarge, modifier = Modifier.fillMaxWidth())
}

/** Two bars, the pause sign (the core icon set has no Pause icon). */
@Composable
private fun PauseGlyph() {
    val color = androidx.compose.material3.LocalContentColor.current
    Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        repeat(2) { Box(Modifier.size(width = 5.dp, height = 16.dp).clip(RoundedCornerShape(1.dp)).background(color)) }
    }
}

/**
 * "Thinking" with three dots that fade in turn, like the chat apps cfg compared Geeg with; once
 * Geeg reports a step it says that instead ("Checking the weather").
 */
@Composable
private fun ThinkingLine(stepText: String = "") {
    val t = rememberInfiniteTransition(label = "thinking")
    val step by t.animateFloat(0f, 3f, infiniteRepeatable(tween(1200)), label = "step")
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(
            stepText.ifEmpty { stringResource(R.string.call_thinking) },
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            fontFamily = FontFamily.Serif,
        )
        Spacer(Modifier.width(6.dp))
        repeat(3) { i ->
            Box(
                Modifier
                    .padding(horizontal = 2.dp)
                    .size(6.dp)
                    .alpha(if (step.toInt() == i) 1f else 0.3f)
                    .clip(CircleShape)
                    .background(MaterialTheme.colorScheme.onSurfaceVariant),
            )
        }
    }
}
