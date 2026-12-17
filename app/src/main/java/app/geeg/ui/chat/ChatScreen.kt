package app.geeg.ui.chat

import androidx.compose.animation.togetherWith
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Call
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.geeg.AppInfo
import app.geeg.R
import app.geeg.providers.Provider
import app.geeg.router.Attempt
import app.geeg.router.Attempt.Outcome
import app.geeg.spend.Usd
import app.geeg.ui.chat.ChatItem.Problem
import app.geeg.ui.theme.GeegText

private val ReadingWidth = 720.dp
private const val MICROS_PER_CENT = Usd.MICROS_PER_DOLLAR / 100

@Composable
fun ChatRoute(
    viewModel: ChatViewModel,
    onOpenSettings: () -> Unit,
    onStartCall: (() -> Unit)? = null,
    onOpenLink: ((String) -> Unit)? = null,
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    androidx.compose.runtime.CompositionLocalProvider(LocalOpenLink provides onOpenLink) { ChatScreen(
        state = state,
        onSend = viewModel::send,
        onStop = viewModel::stop,
        onRetry = viewModel::retry,
        onNewChat = viewModel::newChat,
        onPick = viewModel::pick,
        onOpenSettings = onOpenSettings,
        onStartCall = onStartCall,
        onCarryOn = viewModel::carryOn,
        onSomethingElse = viewModel::somethingElse,
        onRetryStuck = viewModel::retryStuck,
        onAskAgain = viewModel::askAgain,
        onContinue = viewModel::continueAnswer,
    ) }
}

/** Opens a geeg:// link from an answer or the menu (memory, projects, a project, a project file). */
val LocalOpenLink = androidx.compose.runtime.staticCompositionLocalOf<((String) -> Unit)?> { null }

private val GEEG_LINK = Regex("""\[([^\]]+)]\((geeg://[^)\s]+)\)""")

/**
 * The text an answer shows and its link chips. A link alone on its own line becomes only a chip
 * (otherwise "Open Garage shelves" shows twice); a link inside a sentence keeps its label in the text.
 */
internal fun answerText(text: String): Pair<String, List<Pair<String, String>>> {
    val links = GEEG_LINK.findAll(text).map { it.groupValues[1] to it.groupValues[2] }.toList()
    val shown = text.lines()
        .filterNot { line -> line.isNotBlank() && GEEG_LINK.replace(line, "").isBlank() }
        .joinToString("\n")
        .replace(GEEG_LINK) { it.groupValues[1] }
        .trimEnd()
    return shown to links
}

private val BOLD = Regex("""\*\*(.+?)\*\*|__(.+?)__""")
private val HEADING = Regex("""^#{1,6}\s+(.+?)\s*#*$""")
private val BULLET = Regex("""^(\s*)[*-]\s+""")

/**
 * Light Markdown for answers (bigger models write it): **bold**, "# Heading" lines as bold, and
 * "* item" / "- item" as "• item". The marks themselves are not shown. Text without any is unchanged.
 */
internal fun richText(text: String): androidx.compose.ui.text.AnnotatedString =
    androidx.compose.ui.text.buildAnnotatedString {
        val bold = androidx.compose.ui.text.SpanStyle(fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
        text.split("\n").forEachIndexed { i, raw ->
            if (i > 0) append("\n")
            val heading = HEADING.matchEntire(raw)
            val line = heading?.groupValues?.get(1) ?: raw.replace(BULLET) { it.groupValues[1] + "• " }
            val start = length
            var at = 0
            for (m in BOLD.findAll(line)) {
                append(line.substring(at, m.range.first))
                val from = length
                append(m.groupValues[1].ifEmpty { m.groupValues[2] })
                addStyle(bold, from, length)
                at = m.range.last + 1
            }
            append(line.substring(at))
            if (heading != null) addStyle(bold, start, length)
        }
    }

/** Phase 15: "Where was I" when Geeg opens on an older conversation. */
@Composable
private fun ResumeCard(topic: String, onCarryOn: () -> Unit, onSomethingElse: () -> Unit) {
    Surface(
        color = MaterialTheme.colorScheme.secondaryContainer,
        shape = RoundedCornerShape(16.dp),
        modifier = Modifier.widthIn(max = ReadingWidth).fillMaxWidth().padding(16.dp),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(stringResource(R.string.resume_title), style = MaterialTheme.typography.titleSmall)
            Text(topic, style = MaterialTheme.typography.bodyMedium, maxLines = 3)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = onCarryOn) { Text(stringResource(R.string.resume_carry_on)) }
                OutlinedButton(onClick = onSomethingElse) { Text(stringResource(R.string.resume_something_else)) }
            }
        }
    }
}

@Composable
fun ChatScreen(
    state: ChatUiState,
    onSend: (String) -> Unit,
    onStop: () -> Unit,
    onRetry: () -> Unit,
    onNewChat: () -> Unit,
    onPick: (Provider?) -> Unit,
    onOpenSettings: () -> Unit,
    onStartCall: (() -> Unit)? = null,
    onCarryOn: () -> Unit = {},
    onSomethingElse: () -> Unit = {},
    onRetryStuck: () -> Unit = {},
    onAskAgain: () -> Unit = {},
    onContinue: () -> Unit = {},
) {
    var draft by rememberSaveable { mutableStateOf("") }
    val haptics = androidx.compose.ui.platform.LocalHapticFeedback.current
    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal),
        topBar = {
            ChatTopBar(
                spentTodayMicros = state.spentTodayMicros,
                canStartNewChat = state.items.isNotEmpty(),
                onNewChat = onNewChat,
                onOpenSettings = onOpenSettings,
                onStartCall = onStartCall,
            )
        },
        bottomBar = {
            Composer(
                draft = draft,
                onDraftChange = { draft = it },
                pick = state.pick,
                onPick = onPick,
                sending = state.sending,
                onSend = {
                    haptics.performHapticFeedback(androidx.compose.ui.hapticfeedback.HapticFeedbackType.TextHandleMove)
                    onSend(draft)
                    draft = ""
                },
                onStop = {
                    haptics.performHapticFeedback(androidx.compose.ui.hapticfeedback.HapticFeedbackType.LongPress)
                    onStop()
                },
            )
        },
    ) { innerPadding ->
        Box(
            modifier = Modifier.fillMaxSize().padding(innerPadding),
            contentAlignment = Alignment.TopCenter,
        ) {
            Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally) {
                state.resume?.let { ResumeCard(it, onCarryOn, onSomethingElse) }
                if (state.items.isEmpty()) {
                    Greeting()
                } else {
                    MessageList(
                        state = state,
                        onRetry = onRetry,
                        onOpenSettings = onOpenSettings,
                        onRetryStuck = onRetryStuck,
                        onStop = onStop,
                        onAskAgain = onAskAgain,
                        onContinue = onContinue,
                    )
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ChatTopBar(
    spentTodayMicros: Long,
    canStartNewChat: Boolean,
    onNewChat: () -> Unit,
    onOpenSettings: () -> Unit,
    onStartCall: (() -> Unit)?,
) {
    TopAppBar(
        title = { Text(AppInfo.NAME) },
        actions = {
            SpentToday(spentTodayMicros)
            if (onStartCall != null) {
                IconButton(onClick = onStartCall) {
                    Icon(Icons.Filled.Call, contentDescription = stringResource(R.string.call_start))
                }
            }
            IconButton(onClick = onNewChat, enabled = canStartNewChat) {
                Icon(Icons.Filled.Add, contentDescription = stringResource(R.string.new_chat))
            }
            IconButton(onClick = onOpenSettings) {
                Icon(Icons.Filled.Settings, contentDescription = stringResource(R.string.settings_title))
            }
            LocalOpenLink.current?.let { open ->
                var menu by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
                IconButton(onClick = { menu = true }) {
                    Icon(Icons.Filled.MoreVert, contentDescription = "More")
                }
                androidx.compose.material3.DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                    androidx.compose.material3.DropdownMenuItem(text = { Text("Memory") }, onClick = { menu = false; open("geeg://memory") })
                    androidx.compose.material3.DropdownMenuItem(text = { Text("Projects") }, onClick = { menu = false; open("geeg://projects") })
                }
            }
        },
        colors = TopAppBarDefaults.topAppBarColors(containerColor = MaterialTheme.colorScheme.background),
    )
}

/** Today's total for all providers, rounded down to whole cents. */
@Composable
private fun SpentToday(micros: Long) {
    val cents = Usd.format(micros / MICROS_PER_CENT * MICROS_PER_CENT)
    val label = if (micros in 1 until MICROS_PER_CENT) {
        stringResource(R.string.spent_today_under_a_cent)
    } else {
        stringResource(R.string.spent_today, cents)
    }
    val description = stringResource(R.string.spent_today_description, Usd.format(micros))
    Text(
        text = label,
        modifier = Modifier.padding(horizontal = 8.dp).semantics { contentDescription = description },
        style = MaterialTheme.typography.labelLarge,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun Greeting() {
    Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
        Text(
            text = stringResource(R.string.greeting),
            style = GeegText.Greeting,
            textAlign = TextAlign.Center,
        )
    }
}

@Composable
private fun MessageList(
    state: ChatUiState,
    onRetry: () -> Unit,
    onOpenSettings: () -> Unit,
    onRetryStuck: () -> Unit = {},
    onStop: () -> Unit = {},
    onAskAgain: () -> Unit = {},
    onContinue: () -> Unit = {},
) {
    val items = state.items
    val sending = state.sending
    val streaming = state.streaming
    val listState = rememberLazyListState()
    // A new row jumps to the end; while words stream in, the list follows the newest line,
    // unless cfg has scrolled up to read.
    LaunchedEffect(items.size, sending) {
        val rows = items.size + if (sending) 1 else 0
        if (rows > 0) listState.scrollToEnd(rows - 1, animate = true)
    }
    LaunchedEffect(streaming.length / 40, state.stalled, state.step) {
        val rows = items.size + if (sending) 1 else 0
        if (rows > 0 && listState.nearEnd()) listState.scrollToEnd(rows - 1, animate = true)
    }
    val continuable = canContinue(items)
    val lastAnswerId = (items.lastOrNull() as? ChatItem.Answer)?.takeIf { !sending }?.id
    LazyColumn(
        modifier = Modifier.widthIn(max = ReadingWidth).fillMaxSize(),
        state = listState,
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 16.dp),
        verticalArrangement = Arrangement.spacedBy(24.dp),
    ) {
        items(items, key = { it.id }) { item ->
            // New rows fade and slide in instead of popping, like the big assistant apps.
            Box(Modifier.animateItem()) {
                when (item) {
                    is ChatItem.User -> UserBubble(item)
                    is ChatItem.Answer -> AnswerRow(item, onAskAgain = if (item.id == lastAnswerId && !item.stopped) onAskAgain else null)
                    is Problem -> ProblemRow(item, onRetry, onOpenSettings, onContinue = if (continuable) onContinue else null)
                }
            }
        }
        if (sending) {
            // While waiting: what Geeg is doing and for how long; then the answer, word by word.
            item(key = "thinking") {
                Column(Modifier.animateItem(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (streaming.isNotEmpty()) {
                        SelectionContainer { Text(text = richText(streaming), style = GeegText.Assistant) }
                    }
                    // Hidden only once the words are coming (a Continue shows its step under the kept text).
                    if (streaming.isEmpty() || state.step != app.geeg.providers.Steps.WRITING || state.stalled) {
                        ThinkingRow(step = state.step, since = state.workingSince)
                    }
                    if (state.stalled) StuckRow(onRetryStuck, onStop)
                }
            }
        }
    }
}

/** True when the end of the list is on screen or close below it (cfg is not reading further up). */
private fun androidx.compose.foundation.lazy.LazyListState.nearEnd(): Boolean {
    val info = layoutInfo
    val last = info.visibleItemsInfo.lastOrNull() ?: return true
    if (last.index < info.totalItemsCount - 1) return false
    return last.offset + last.size - info.viewportEndOffset < info.viewportSize.height
}

/** Scrolls so the bottom of row [index] sits at the bottom of the screen (a tall answer shows its newest words). */
private suspend fun androidx.compose.foundation.lazy.LazyListState.scrollToEnd(index: Int, animate: Boolean) {
    if (layoutInfo.visibleItemsInfo.none { it.index == index }) scrollToItem(index)
    val row = layoutInfo.visibleItemsInfo.firstOrNull { it.index == index } ?: return
    val distance = (row.offset + row.size + layoutInfo.afterContentPadding - layoutInfo.viewportEndOffset).toFloat()
    if (distance <= 0f) return
    if (animate) animateScrollBy(distance) else scrollBy(distance)
}

/** Shown when nothing has moved for a while: say so, and offer Retry and Stop. */
@Composable
private fun StuckRow(onRetry: () -> Unit, onStop: () -> Unit) {
    Column(
        Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            stringResource(R.string.stuck_title),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = onRetry) {
                Icon(androidx.compose.material.icons.Icons.Filled.Refresh, contentDescription = null, modifier = Modifier.size(18.dp))
                Spacer(Modifier.size(6.dp))
                Text(stringResource(R.string.retry))
            }
            OutlinedButton(onClick = onStop) { Text(stringResource(R.string.stop)) }
        }
    }
}

@Composable
private fun UserBubble(item: ChatItem.User) {
    Box(
        modifier = Modifier.fillMaxWidth().padding(start = 48.dp),
        contentAlignment = Alignment.CenterEnd,
    ) {
        Surface(
            color = MaterialTheme.colorScheme.surfaceVariant,
            contentColor = MaterialTheme.colorScheme.onSurface,
            shape = RoundedCornerShape(20.dp),
        ) {
            SelectionContainer {
                Text(
                    text = item.text,
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
                    style = MaterialTheme.typography.bodyLarge,
                )
            }
        }
    }
}

@Composable
private fun AnswerRow(item: ChatItem.Answer, onAskAgain: (() -> Unit)? = null) {
    val (shown, links) = answerText(item.text)
    val open = LocalOpenLink.current
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SelectionContainer {
            Text(text = richText(shown), style = GeegText.Assistant)
        }
        if (open != null && links.isNotEmpty()) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                links.take(3).forEach { (title, link) ->
                    androidx.compose.material3.AssistChip(onClick = { open(link) }, label = { Text(title) })
                }
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                text = if (item.stopped) stringResource(R.string.answer_stopped) else answerCaption(item),
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.weight(1f, fill = false),
            )
            if (onAskAgain != null) {
                val again = stringResource(R.string.ask_again)
                IconButton(onClick = onAskAgain, modifier = Modifier.size(36.dp).semantics { contentDescription = again }) {
                    Icon(
                        androidx.compose.material.icons.Icons.Filled.Refresh,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(18.dp),
                    )
                }
            }
        }
    }
}

/** "ChatGPT · gpt-x", or "Claude failed (rate limit) — answered by ChatGPT · gpt-x" after a fallback. */
@Composable
private fun answerCaption(item: ChatItem.Answer): String {
    val answeredBy = item.provider.displayName
    if (item.attempts.isEmpty()) {
        return stringResource(R.string.caption_direct, answeredBy, item.model)
    }
    val earlier = item.attempts.map { attemptCaption(it) }.joinToString(", ")
    return stringResource(R.string.caption_fallback, earlier, answeredBy, item.model)
}

@Composable
private fun attemptCaption(attempt: Attempt): String {
    val name = attempt.provider.displayName
    return when (attempt.outcome) {
        Outcome.NO_KEY -> stringResource(R.string.caption_skipped, name, stringResource(R.string.outcome_no_key))
        Outcome.CAP_REACHED ->
            stringResource(R.string.caption_skipped, name, stringResource(R.string.outcome_cap_reached))
        Outcome.AUTH -> stringResource(R.string.caption_failed, name, stringResource(R.string.outcome_auth))
        Outcome.RATE_LIMIT ->
            stringResource(R.string.caption_failed, name, stringResource(R.string.outcome_rate_limit))
        Outcome.SERVER -> stringResource(R.string.caption_failed, name, stringResource(R.string.outcome_server))
        Outcome.NETWORK -> stringResource(R.string.caption_failed, name, stringResource(R.string.outcome_network))
        Outcome.BAD_REQUEST ->
            stringResource(R.string.caption_failed, name, stringResource(R.string.outcome_bad_request))
        Outcome.REFUSAL -> stringResource(R.string.caption_failed, name, stringResource(R.string.outcome_refusal))
        Outcome.EMPTY -> stringResource(R.string.caption_failed, name, stringResource(R.string.outcome_empty))
        Outcome.UNAVAILABLE ->
            stringResource(R.string.caption_skipped, name, stringResource(R.string.outcome_unavailable))
    }
}

@Composable
private fun ProblemRow(item: Problem, onRetry: () -> Unit, onOpenSettings: () -> Unit, onContinue: (() -> Unit)? = null) {
    val needsKey = item.kind == Problem.Kind.NEEDS_KEY
    val title = when (item.kind) {
        Problem.Kind.NEEDS_KEY -> stringResource(R.string.problem_needs_key)
        Problem.Kind.ALL_FAILED -> stringResource(R.string.problem_all_failed)
        Problem.Kind.STOPPED ->
            stringResource(if (onContinue != null) R.string.problem_stopped_partial else R.string.problem_stopped)
        Problem.Kind.UNEXPECTED -> stringResource(R.string.problem_unexpected)
    }
    val details = if (needsKey) {
        listOf(stringResource(R.string.problem_needs_key_detail))
    } else {
        item.attempts.map { it.message }
    }
    Column(
        modifier = Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite },
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(text = title, style = MaterialTheme.typography.titleMedium)
        for (detail in details) {
            Text(
                text = detail,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (needsKey) {
                Button(onClick = onOpenSettings) { Text(stringResource(R.string.open_settings)) }
            }
            if (onContinue != null) {
                // "Play": carry on from where the answer was stopped.
                Button(onClick = onContinue) {
                    Icon(androidx.compose.material.icons.Icons.Filled.PlayArrow, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.size(6.dp))
                    Text(stringResource(R.string.continue_answer))
                }
            }
            OutlinedButton(onClick = onRetry) { Text(stringResource(R.string.retry)) }
        }
    }
}

/**
 * "Checking memory and projects · 4 s": what Geeg is doing now, with a light sweeping across the
 * words the way Claude and ChatGPT show their thinking. Before the first step it says "Thinking".
 */
@Composable
internal fun ThinkingRow(step: String = "", since: Long = 0) {
    val label = step.ifEmpty { stringResource(R.string.thinking_short) }
    val spoken = step.ifEmpty { stringResource(R.string.thinking) }
    var seconds by remember { androidx.compose.runtime.mutableLongStateOf(0L) }
    LaunchedEffect(since) {
        seconds = 0L
        while (since > 0) {
            kotlinx.coroutines.delay(1_000)
            seconds = ((System.currentTimeMillis() - since) / 1000).coerceAtLeast(0)
        }
    }
    val transition = rememberInfiniteTransition(label = "thinking")
    val sweep by transition.animateFloat(
        initialValue = -1f,
        targetValue = 2f,
        animationSpec = infiniteRepeatable(tween(durationMillis = 1_600)),
        label = "sweep",
    )
    val dim = MaterialTheme.colorScheme.onSurfaceVariant
    val bright = MaterialTheme.colorScheme.onSurface
    val brush = androidx.compose.ui.graphics.Brush.linearGradient(
        colors = listOf(dim, bright, dim),
        start = androidx.compose.ui.geometry.Offset(sweep * 600f - 200f, 0f),
        end = androidx.compose.ui.geometry.Offset(sweep * 600f + 200f, 0f),
    )
    Row(
        modifier = Modifier
            .heightIn(min = 24.dp)
            .semantics(mergeDescendants = true) {
                contentDescription = spoken
                liveRegion = LiveRegionMode.Polite
            },
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        ThinkingDots()
        androidx.compose.animation.AnimatedContent(
            targetState = label,
            transitionSpec = {
                (androidx.compose.animation.fadeIn(tween(220)) + androidx.compose.animation.slideInVertically { it / 2 }) togetherWith
                    androidx.compose.animation.fadeOut(tween(160))
            },
            label = "step",
        ) { shown ->
            Text(shown, style = MaterialTheme.typography.bodyLarge.copy(brush = brush))
        }
        if (seconds >= 2) {
            Text("· ${seconds}s", style = MaterialTheme.typography.labelMedium, color = dim)
        }
    }
}

@Composable
private fun ThinkingDots() {
    val transition = rememberInfiniteTransition(label = "dots")
    Row(horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.CenterVertically) {
        repeat(3) { dot ->
            val alpha by transition.animateFloat(
                initialValue = 0.3f,
                targetValue = 1f,
                animationSpec = infiniteRepeatable(
                    animation = tween(durationMillis = 600, delayMillis = dot * 150),
                    repeatMode = RepeatMode.Reverse,
                ),
                label = "dot",
            )
            Box(
                Modifier
                    .size(8.dp)
                    .alpha(alpha)
                    .background(MaterialTheme.colorScheme.onSurfaceVariant, CircleShape),
            )
        }
    }
}

@Composable
private fun Composer(
    draft: String,
    onDraftChange: (String) -> Unit,
    pick: Provider?,
    onPick: (Provider?) -> Unit,
    sending: Boolean,
    onSend: () -> Unit,
    onStop: () -> Unit,
) {
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .background(MaterialTheme.colorScheme.background)
            .windowInsetsPadding(
                WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal + WindowInsetsSides.Bottom),
            )
            .padding(start = 16.dp, end = 16.dp, bottom = 8.dp),
        contentAlignment = Alignment.Center,
    ) {
        Surface(
            modifier = Modifier.widthIn(max = ReadingWidth).fillMaxWidth(),
            shape = RoundedCornerShape(24.dp),
            color = MaterialTheme.colorScheme.surface,
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        ) {
            Column(Modifier.padding(start = 8.dp, end = 8.dp, bottom = 8.dp)) {
                TextField(
                    value = draft,
                    onValueChange = onDraftChange,
                    modifier = Modifier.fillMaxWidth(),
                    textStyle = MaterialTheme.typography.bodyLarge,
                    placeholder = { Text(stringResource(R.string.composer_hint)) },
                    keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences),
                    maxLines = 6,
                    colors = TextFieldDefaults.colors(
                        focusedContainerColor = Color.Transparent,
                        unfocusedContainerColor = Color.Transparent,
                        focusedIndicatorColor = Color.Transparent,
                        unfocusedIndicatorColor = Color.Transparent,
                        focusedPlaceholderColor = MaterialTheme.colorScheme.onSurfaceVariant,
                        unfocusedPlaceholderColor = MaterialTheme.colorScheme.onSurfaceVariant,
                    ),
                )
                Row(verticalAlignment = Alignment.CenterVertically) {
                    ModelChip(pick, onPick)
                    Spacer(Modifier.weight(1f))
                    if (sending) {
                        StopButton(onStop)
                    } else {
                        FilledIconButton(onClick = onSend, enabled = draft.isNotBlank()) {
                            Icon(Icons.AutoMirrored.Filled.Send, contentDescription = stringResource(R.string.send))
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun StopButton(onStop: () -> Unit) {
    val description = stringResource(R.string.stop)
    FilledIconButton(
        onClick = onStop,
        modifier = Modifier.semantics { contentDescription = description },
    ) {
        Box(Modifier.size(14.dp).background(LocalContentColor.current, RoundedCornerShape(2.dp)))
    }
}

/** The manual model pick: Auto lets the router choose, a provider puts that one first. */
@Composable
private fun ModelChip(pick: Provider?, onPick: (Provider?) -> Unit) {
    var open by remember { mutableStateOf(false) }
    val auto = stringResource(R.string.model_auto)
    val description = stringResource(R.string.model_chip_description, pick?.displayName ?: auto)
    Box {
        Surface(
            onClick = { open = true },
            modifier = Modifier.semantics { contentDescription = description },
            shape = RoundedCornerShape(16.dp),
            color = Color.Transparent,
            contentColor = MaterialTheme.colorScheme.onSurfaceVariant,
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        ) {
            Row(
                modifier = Modifier.heightIn(min = 32.dp).padding(start = 12.dp, end = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(text = pick?.displayName ?: auto, style = MaterialTheme.typography.labelLarge)
                Icon(Icons.Filled.ArrowDropDown, contentDescription = null)
            }
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            for (choice in listOf<Provider?>(null) + Provider.entries) {
                DropdownMenuItem(
                    text = { Text(choice?.displayName ?: auto) },
                    onClick = {
                        onPick(choice)
                        open = false
                    },
                    modifier = Modifier.semantics { selected = choice == pick },
                    trailingIcon = {
                        if (choice == pick) Icon(Icons.Filled.Check, contentDescription = null)
                    },
                )
            }
        }
    }
}
