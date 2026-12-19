package app.geeg.ui.dot

import android.Manifest
import android.content.pm.PackageManager
import android.view.WindowManager
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Call
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.geeg.Geegee
import app.geeg.call.CallViewModel
import app.geeg.dot.DotJob
import app.geeg.providers.ChatMessage
import app.geeg.ui.chat.ChatItem
import app.geeg.ui.chat.ChatViewModel
import app.geeg.ui.chat.answerText
import app.geeg.ui.chat.richText
import java.time.ZoneId
import kotlinx.coroutines.delay

/** A question on the screen that wants a yes or no: a laptop job held for one ([jobId]), or one of the phone's tools. */
data class DotAsk(val title: String, val detail: String, val jobId: String?)

private enum class Page { THREAD, MENU, ACTIVITY, JOB, BRAIN, BRAIN_SERVICE }

/**
 * The conductor's screen (docs/COMMANDS.md section 21): one thread with Geegee, which cfg talks or
 * types to. The phone button starts a call that runs on this same screen; the name opens what the
 * laptop is doing. It asks for the microphone, keeps the screen on during a call, and ends the call
 * when the screen is left.
 */
@Composable
fun DotRoute(
    chat: ChatViewModel,
    call: CallViewModel,
    dot: DotViewModel,
    listenOnOpen: Boolean,
    /** Goes up by one each time the phone's assistant button opens the app: a call starts. */
    assistPresses: Int = 0,
    onOpenSettings: () -> Unit = {},
    onOpenMemory: (() -> Unit)? = null,
    onOpenProjects: (() -> Unit)? = null,
    onOpenLink: (String) -> Unit = {},
) {
    val context = LocalContext.current
    val chatState by chat.state.collectAsStateWithLifecycle()
    val callState by call.state.collectAsStateWithLifecycle()
    val jobs by dot.jobs.collectAsStateWithLifecycle()
    val lines by dot.lines.collectAsStateWithLifecycle()
    val accentIndex by dot.accent.collectAsStateWithLifecycle()
    val accent = DotColors.accent(accentIndex)

    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) call.start()
    }
    val startCall: () -> Unit = {
        val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        if (granted) call.start() else permission.launch(Manifest.permission.RECORD_AUDIO)
    }
    LaunchedEffect(Unit) {
        dot.hello()
        if (listenOnOpen && dot.firstOpen()) startCall()
    }
    LaunchedEffect(assistPresses) { if (assistPresses > 0) startCall() }
    val activity = context as? android.app.Activity
    DisposableEffect(callState.active) {
        if (callState.active) activity?.window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        onDispose { activity?.window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) }
    }
    DisposableEffect(Unit) { onDispose { call.end() } }

    // A slow tick keeps the times, the call's clock and a tool's lapsing question up to date.
    var tick by remember { mutableIntStateOf(0) }
    var callStarted by remember { mutableLongStateOf(0L) }
    LaunchedEffect(callState.active) {
        if (callState.active) callStarted = System.currentTimeMillis()
        while (true) {
            delay(1_000)
            tick++
        }
    }
    val now = remember(tick) { System.currentTimeMillis() }
    val rows = remember(lines, jobs, chatState, callState, tick / 30) {
        DotThread.rows(lines, jobs, chatState, callState, ZoneId.systemDefault(), System.currentTimeMillis())
    }
    val waitingJob = jobs.firstOrNull { it.state == DotJob.State.WAITING_FOR_YES }
    val toolWaiting = remember(lines.size, tick / 3) { dot.toolWaiting() }
    val ask = when {
        waitingJob != null -> DotAsk("Allow ${Geegee.NAME} to do this?", waitingJob.ask ?: waitingJob.title, waitingJob.id)
        toolWaiting -> DotAsk(
            "Allow ${Geegee.NAME} to do this?",
            lines.lastOrNull { it.message.role == ChatMessage.Role.ASSISTANT }?.message?.text.orEmpty(),
            null,
        )
        else -> null
    }

    var page by rememberSaveable { mutableStateOf(Page.THREAD) }
    var jobId by rememberSaveable { mutableStateOf<String?>(null) }
    var serviceName by rememberSaveable { mutableStateOf<String?>(null) }
    BackHandler(enabled = page != Page.THREAD) {
        page = when (page) {
            Page.JOB -> Page.ACTIVITY
            Page.BRAIN -> Page.MENU
            Page.BRAIN_SERVICE -> Page.BRAIN
            else -> Page.THREAD
        }
    }

    DotTheme(accent) {
        when (page) {
            Page.THREAD -> DotScreen(
                rows = rows,
                mood = DotThread.mood(callState, chatState, jobs),
                status = DotThread.status(callState, chatState, jobs),
                accent = accent,
                name = Geegee.NAME,
                inCall = callState.active || callState.starting,
                muted = callState.call.paused,
                callClock = if (callState.active) DotThread.clock(now - callStarted) else "",
                workingJobs = jobs.count { it.state == DotJob.State.WORKING },
                ask = ask,
                problem = callState.problem,
                onSend = chat::send,
                onCall = startCall,
                onEndCall = call::end,
                onMute = { if (callState.call.paused) call.resume() else call.pause() },
                onMenu = { page = Page.MENU },
                onActivity = { page = Page.ACTIVITY },
                onAllow = { ask?.let { if (it.jobId != null) dot.approve(it.jobId) else chat.send("yes") } },
                onDeny = { ask?.let { if (it.jobId != null) dot.deny(it.jobId) else chat.send("no") } },
                onRetry = chat::retry,
                onRate = dot::rate,
                onOpenJob = { id -> jobId = id; dot.opened(id); page = Page.JOB },
                onOpenLink = onOpenLink,
                onSeen = dot::opened,
            )
            Page.MENU -> DotMenu(
                accentIndex = accentIndex,
                onBack = { page = Page.THREAD },
                onActivity = { page = Page.ACTIVITY },
                onMemory = onOpenMemory,
                onProjects = onOpenProjects,
                onSettings = onOpenSettings,
                onNewConversation = { chat.newChat(); page = Page.THREAD },
                onAccent = dot::pickAccent,
                kokoroAvailable = callState.kokoroAvailable,
                kokoro = callState.kokoro,
                onKokoro = call::useKokoro,
                soniqo = callState.soniqo,
                onSoniqo = call::useSoniqo,
                onBrain = { dot.loadBrain(); page = Page.BRAIN },
            )
            Page.BRAIN -> {
                val brain by dot.brain.collectAsStateWithLifecycle()
                val live by dot.brainLive.collectAsStateWithLifecycle()
                DotBrain(
                    state = brain,
                    live = live,
                    onBack = { page = Page.MENU },
                    onSwitch = dot::brainOn,
                    onKeyless = dot::brainKeyless,
                    onPick = dot::brainPick,
                    onService = { provider -> serviceName = provider.name; page = Page.BRAIN_SERVICE },
                    onSight = dot::brainSight,
                )
            }
            Page.BRAIN_SERVICE -> {
                val brain by dot.brain.collectAsStateWithLifecycle()
                val live by dot.brainLive.collectAsStateWithLifecycle()
                val provider = app.geeg.agent.BrainProvider.entries.firstOrNull { it.name == serviceName }
                if (provider == null) {
                    LaunchedEffect(Unit) { page = Page.BRAIN }
                } else {
                    DotBrainService(
                        provider = provider,
                        state = brain,
                        live = live,
                        onBack = { page = Page.BRAIN },
                        onKey = dot::brainKey,
                        onKeyless = dot::brainKeyless,
                        onPick = dot::brainPick,
                        onModel = dot::brainModel,
                        onTest = dot::brainTest,
                        onListModels = dot::brainModels,
                        onOpenLink = onOpenLink,
                        onHome = dot::brainHome,
                    )
                }
            }
            Page.ACTIVITY -> DotActivityList(
                jobs = jobs,
                accent = accent,
                mood = DotThread.mood(callState, chatState, jobs),
                name = Geegee.NAME,
                now = now,
                onBack = { page = Page.THREAD },
                onOpen = { id -> jobId = id; dot.opened(id); page = Page.JOB },
                laptop = remember(tick / 5) { runCatching { dot.laptop() }.getOrDefault(false) },
            )
            Page.JOB -> {
                val job = jobs.firstOrNull { it.id == jobId }
                if (job == null) {
                    LaunchedEffect(Unit) { page = Page.ACTIVITY }
                } else {
                    DotActivityJob(
                        job = job,
                        now = now,
                        onBack = { page = Page.ACTIVITY },
                        onAllow = { dot.approve(job.id) },
                        onDeny = { dot.deny(job.id) },
                        onCancel = { dot.cancel(job.id) },
                        onRate = { good -> dot.rate(job.id, good) },
                    )
                }
            }
        }
    }
}

/** Black, with Geegee's accent as the one colour, whatever the rest of the app wears. */
@Composable
fun DotTheme(accent: Color, content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = accent,
            onPrimary = DotColors.onAccent(accent),
            background = DotColors.Background,
            onBackground = DotColors.Text,
            surface = DotColors.Raised,
            onSurface = DotColors.Text,
            surfaceVariant = DotColors.Bubble,
            onSurfaceVariant = DotColors.Muted,
            outlineVariant = DotColors.Hairline,
            error = DotColors.Danger,
        ),
        content = content,
    )
}

private val BubbleText = TextStyle(fontSize = 16.sp, lineHeight = 22.sp)

@Composable
fun DotScreen(
    rows: List<DotThread.Row>,
    mood: DotThread.Mood,
    status: String,
    accent: Color,
    name: String,
    inCall: Boolean = false,
    muted: Boolean = false,
    callClock: String = "",
    workingJobs: Int = 0,
    ask: DotAsk? = null,
    /** A call that could not start, in words. */
    problem: String? = null,
    onSend: (String) -> Unit = {},
    onCall: () -> Unit = {},
    onEndCall: () -> Unit = {},
    onMute: () -> Unit = {},
    onMenu: () -> Unit = {},
    onActivity: () -> Unit = {},
    onAllow: () -> Unit = {},
    onDeny: () -> Unit = {},
    onRetry: () -> Unit = {},
    onRate: (String, Boolean) -> Unit = { _, _ -> },
    onOpenJob: (String) -> Unit = {},
    onOpenLink: (String) -> Unit = {},
    /** A result came onto the screen: it counts as seen. */
    onSeen: (String) -> Unit = {},
) {
    val listState = rememberLazyListState()
    val lastSize = (rows.lastOrNull() as? DotThread.Row.Saying)?.text?.length ?: (rows.lastOrNull() as? DotThread.Row.Hearing)?.text?.length ?: 0
    LaunchedEffect(rows.size, lastSize) {
        if (rows.isEmpty()) return@LaunchedEffect
        listState.scrollToItem(rows.lastIndex, Int.MAX_VALUE / 2)
        // A result taller than the screen is read from its top, not from its list of sources.
        if ((rows.last() as? DotThread.Row.Theirs)?.job != null) {
            val info = listState.layoutInfo
            val room = info.viewportSize.height - info.beforeContentPadding - info.afterContentPadding
            val last = info.visibleItemsInfo.lastOrNull { it.index == rows.lastIndex }
            if (last != null && last.size > room) listState.scrollToItem(rows.lastIndex, 0)
        }
    }
    val avatarSize by animateDpAsState(if (inCall) 104.dp else 76.dp, tween(260), label = "avatar")
    // The header's real height: its status line may take two lines, and the top inset differs by phone.
    var headerPx by remember { mutableIntStateOf(0) }
    val headerHeight = if (headerPx > 0) with(LocalDensity.current) { headerPx.toDp() } - HEADER_MARGIN else avatarSize + 104.dp

    Box(Modifier.fillMaxSize().background(DotColors.Background)) {
        Column(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal + WindowInsetsSides.Bottom)).imePadding()) {
            LazyColumn(
                state = listState,
                modifier = Modifier.weight(1f).fillMaxWidth(),
                contentPadding = PaddingValues(start = 14.dp, end = 14.dp, top = headerHeight + 28.dp, bottom = 10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(rows.size) { i ->
                    when (val row = rows[i]) {
                        is DotThread.Row.Time -> TimeRow(row.label)
                        is DotThread.Row.Mine -> MineBubble(row.text, accent, seen = row.seen)
                        is DotThread.Row.Theirs -> TheirsRow(row, accent, onRate, onOpenJob, onOpenLink, onSeen)
                        is DotThread.Row.Hearing -> MineBubble(row.text, accent, seen = false, forming = true)
                        is DotThread.Row.Saying -> TheirsBubble(row.text, onOpenLink)
                        is DotThread.Row.Working -> WorkingRow(row.step)
                        is DotThread.Row.Trouble -> TroubleRow(row.kind, onRetry)
                    }
                }
            }
            if (problem != null) {
                Text(
                    problem,
                    color = DotColors.Danger,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 6.dp).semantics { liveRegion = LiveRegionMode.Polite },
                )
            }
            if (ask != null) AskCard(ask, onAllow, onDeny)
            if (inCall) CallBar(muted, onMute, onEndCall)
            Composer(name, accent, inCall, onSend, onCall, onMenu)
        }
        Header(mood, status, accent, name, avatarSize, inCall, callClock, workingJobs, onMenu, onCall, onEndCall, onActivity, onHeight = { headerPx = it })
    }
}

/** The top of the screen: the thread fades out under it, and Geegee sits in the middle of it. */
@Composable
private fun Header(
    mood: DotThread.Mood,
    status: String,
    accent: Color,
    name: String,
    avatarSize: Dp,
    inCall: Boolean,
    callClock: String,
    workingJobs: Int,
    onMenu: () -> Unit,
    onCall: () -> Unit,
    onEndCall: () -> Unit,
    onActivity: () -> Unit,
    /** Its height in pixels, whenever it changes: the thread starts below it. */
    onHeight: (Int) -> Unit = {},
) {
    Box(
        Modifier
            .fillMaxWidth()
            .onSizeChanged { onHeight(it.height) }
            // Solid behind the face, the name and the status line; the thread only fades in below them, in the
            // header's own bottom margin. As a share of the height (it was "solid to 80%") the fade began above
            // the status line on the N30, and a bubble's words showed through "Active" (Dec 18).
            .drawBehind {
                val fade = HEADER_FADE.toPx().coerceAtMost(size.height)
                val solid = size.height - fade
                drawRect(DotColors.Background, size = androidx.compose.ui.geometry.Size(size.width, solid))
                drawRect(
                    Brush.verticalGradient(listOf(DotColors.Background, Color.Transparent), startY = solid, endY = size.height),
                    topLeft = androidx.compose.ui.geometry.Offset(0f, solid),
                    size = androidx.compose.ui.geometry.Size(size.width, fade),
                )
            }
            .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Top + WindowInsetsSides.Horizontal))
            .padding(start = 14.dp, end = 14.dp, top = 10.dp, bottom = HEADER_MARGIN),
    ) {
        RoundButton("Menu", onMenu, Modifier.align(Alignment.TopStart)) { MenuGlyph() }
        RoundButton(
            if (inCall) "End call" else "Call $name",
            if (inCall) onEndCall else onCall,
            Modifier.align(Alignment.TopEnd),
            background = if (inCall) DotColors.Danger else DotColors.Raised,
        ) {
            Icon(Icons.Filled.Call, contentDescription = null, tint = Color.White, modifier = Modifier.size(22.dp))
        }
        Column(Modifier.align(Alignment.TopCenter), horizontalAlignment = Alignment.CenterHorizontally) {
            Box(Modifier.clip(CircleShape).clickable(onClickLabel = "What $name is working on", onClick = onActivity)) {
                DotAvatar(mood, accent, avatarSize, jobs = workingJobs)
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .clip(RoundedCornerShape(50))
                    .background(DotColors.Raised)
                    .clickable(onClickLabel = "What $name is working on", role = Role.Button, onClick = onActivity)
                    .padding(horizontal = 14.dp, vertical = 6.dp),
            ) {
                Text(name, color = DotColors.Text, fontWeight = FontWeight.SemiBold, fontSize = 16.sp)
                if (callClock.isNotEmpty()) {
                    Spacer(Modifier.width(8.dp))
                    Text(callClock, color = accent, fontSize = 14.sp, fontWeight = FontWeight.Medium)
                } else {
                    Text("  ›", color = DotColors.Muted, fontSize = 16.sp)
                }
            }
            Spacer(Modifier.height(6.dp))
            // Two lines and nearly the whole width: a job's name or a step is not cut short.
            Text(
                status,
                color = DotColors.Muted,
                fontSize = 13.sp,
                lineHeight = 17.sp,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                modifier = Modifier.widthIn(max = (LocalConfiguration.current.screenWidthDp - 48).dp).semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
    }
}

@Composable
internal fun RoundButton(
    label: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    background: Color = DotColors.Raised,
    size: Dp = 48.dp,
    content: @Composable () -> Unit,
) {
    Box(
        modifier
            .size(size)
            .clip(CircleShape)
            .background(background)
            .clickable(role = Role.Button, onClick = onClick)
            .semantics { contentDescription = label },
        contentAlignment = Alignment.Center,
    ) { content() }
}

/** Two lines, the lower one shorter. */
@Composable
private fun MenuGlyph() {
    Canvas(Modifier.size(22.dp)) {
        val stroke = size.height * 0.1f
        drawLine(Color.White, Offset(size.width * 0.12f, size.height * 0.36f), Offset(size.width * 0.88f, size.height * 0.36f), stroke, StrokeCap.Round)
        drawLine(Color.White, Offset(size.width * 0.12f, size.height * 0.66f), Offset(size.width * 0.6f, size.height * 0.66f), stroke, StrokeCap.Round)
    }
}

@Composable
private fun MicGlyph(tint: Color) {
    Canvas(Modifier.size(22.dp)) {
        val w = size.width
        val h = size.height
        val stroke = w * 0.09f
        drawRoundRect(tint, Offset(w * 0.36f, h * 0.1f), androidx.compose.ui.geometry.Size(w * 0.28f, h * 0.5f), androidx.compose.ui.geometry.CornerRadius(w * 0.14f))
        drawArc(tint, 0f, 180f, false, Offset(w * 0.22f, h * 0.18f), androidx.compose.ui.geometry.Size(w * 0.56f, h * 0.56f), style = Stroke(stroke, cap = StrokeCap.Round))
        drawLine(tint, Offset(w * 0.5f, h * 0.74f), Offset(w * 0.5f, h * 0.9f), stroke, StrokeCap.Round)
    }
}

@Composable
private fun ArrowUpGlyph(tint: Color) {
    Canvas(Modifier.size(18.dp)) {
        val w = size.width
        val h = size.height
        val stroke = w * 0.13f
        drawLine(tint, Offset(w * 0.5f, h * 0.88f), Offset(w * 0.5f, h * 0.14f), stroke, StrokeCap.Round)
        drawLine(tint, Offset(w * 0.5f, h * 0.14f), Offset(w * 0.18f, h * 0.46f), stroke, StrokeCap.Round)
        drawLine(tint, Offset(w * 0.5f, h * 0.14f), Offset(w * 0.82f, h * 0.46f), stroke, StrokeCap.Round)
    }
}

@Composable
private fun TimeRow(label: String) {
    Text(
        label,
        color = DotColors.Muted,
        fontSize = 12.sp,
        modifier = Modifier.fillMaxWidth().padding(top = 10.dp, bottom = 2.dp),
        textAlign = androidx.compose.ui.text.style.TextAlign.Center,
    )
}

/** cfg's own lines keep a margin on the left, so the two sides still read apart. */
@Composable
private fun bubbleWidth(): Dp = (LocalConfiguration.current.screenWidthDp * 0.86f).dp

/** Geegee's lines may take the whole row: a long answer breaks into fewer lines. */
@Composable
private fun answerWidth(): Dp = (LocalConfiguration.current.screenWidthDp - 28).dp

@Composable
private fun MineBubble(text: String, accent: Color, seen: Boolean, forming: Boolean = false) {
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.End) {
        Text(
            text,
            color = DotColors.onAccent(accent),
            style = BubbleText,
            modifier = Modifier
                .widthIn(max = bubbleWidth())
                .alpha(if (forming) 0.6f else 1f)
                .clip(RoundedCornerShape(22.dp))
                .background(Brush.verticalGradient(listOf(lerp(accent, Color.White, 0.14f), accent)))
                .padding(horizontal = 16.dp, vertical = 10.dp),
        )
        if (seen) Text("Seen", color = DotColors.Muted, fontSize = 11.sp, modifier = Modifier.padding(top = 3.dp, end = 6.dp))
    }
}

@Composable
private fun TheirsBubble(text: String, onOpenLink: (String) -> Unit) {
    val (body, links) = remember(text) { answerText(text) }
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.Start) {
        SelectionContainer {
            Text(
                richText(body),
                color = DotColors.Text,
                style = BubbleText,
                modifier = Modifier
                    .widthIn(max = answerWidth())
                    .clip(RoundedCornerShape(22.dp))
                    .background(DotColors.Bubble)
                    .padding(horizontal = 16.dp, vertical = 10.dp),
            )
        }
        links.forEach { (label, target) ->
            Text(
                label,
                color = MaterialTheme.colorScheme.primary,
                fontSize = 14.sp,
                fontWeight = FontWeight.Medium,
                modifier = Modifier
                    .padding(top = 6.dp)
                    .clip(RoundedCornerShape(50))
                    .background(DotColors.Raised)
                    .clickable(role = Role.Button) { onOpenLink(target) }
                    .padding(horizontal = 14.dp, vertical = 8.dp),
            )
        }
    }
}

@Composable
private fun TheirsRow(
    row: DotThread.Row.Theirs,
    accent: Color,
    onRate: (String, Boolean) -> Unit,
    onOpenJob: (String) -> Unit,
    onOpenLink: (String) -> Unit,
    onSeen: (String) -> Unit,
) {
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        TheirsBubble(row.text, onOpenLink)
        row.job?.let { job ->
            LaunchedEffect(job.id) { if (!job.told) onSeen(job.id) }
            ResultCard(job, accent, onRate = { good -> onRate(job.id, good) }, onOpen = { onOpenJob(job.id) }, onOpenLink = onOpenLink)
        }
    }
}

/**
 * The result of a job, under the line that announced it. It is shown whole (cfg, Dec 18: "so things
 * don't get cut off"); only a very long one stops after [RESULT_LINES] lines, with the rest one tap away.
 */
@Composable
private fun ResultCard(job: DotJob, accent: Color, onRate: (Boolean) -> Unit, onOpen: () -> Unit, onOpenLink: (String) -> Unit = {}) {
    val shape = RoundedCornerShape(20.dp)
    var expanded by rememberSaveable(job.id) { mutableStateOf(false) }
    var cut by remember(job.id) { mutableStateOf(false) }
    Column(
        Modifier
            .fillMaxWidth()
            .clip(shape)
            .background(DotColors.Card)
            .border(1.dp, DotColors.Hairline, shape)
            .clickable(onClickLabel = "Open the whole result", onClick = onOpen)
            .padding(16.dp),
    ) {
        // The card has the room for what was asked, whole.
        Text(app.geeg.dot.Conductor.title(job.task, CARD_TITLE_CHARS), color = DotColors.Text, fontWeight = FontWeight.SemiBold, fontSize = 16.sp)
        Spacer(Modifier.height(6.dp))
        val body = job.text ?: job.error?.let { if (job.onPhone) it.replaceFirstChar(Char::uppercase) else "The laptop said: $it" } ?: "Nothing came back."
        Text(
            richText(body),
            color = DotColors.Muted,
            style = BubbleText.copy(fontSize = 15.sp),
            maxLines = if (expanded) Int.MAX_VALUE else RESULT_LINES,
            overflow = TextOverflow.Ellipsis,
            onTextLayout = { if (!expanded) cut = it.hasVisualOverflow },
        )
        if (cut || expanded) {
            Text(
                if (expanded) "Show less" else "Show all of it",
                color = accent,
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier
                    .padding(top = 6.dp)
                    .clip(RoundedCornerShape(50))
                    .clickable(role = Role.Button) { expanded = !expanded }
                    .padding(horizontal = 4.dp, vertical = 8.dp),
            )
        }
        job.by?.takeIf { it.isNotBlank() }?.let {
            Spacer(Modifier.height(6.dp))
            Text("Written by $it", color = DotColors.Muted, fontSize = 12.sp)
        }
        Spacer(Modifier.height(12.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Chip("Open", accent, onOpen)
            // The page the result points to (the thing it picked): one tap, the same as saying "open it".
            job.link?.takeIf { it.startsWith("http") }?.let { link ->
                Spacer(Modifier.width(8.dp))
                Chip("Go to the page", accent, { onOpenLink(link) })
            }
            Spacer(Modifier.weight(1f))
            if (job.state == DotJob.State.DONE) Thumbs(job.rated, onRate)
        }
    }
}

/** The room under the header's status line, and how much of it the fade into the thread takes. */
private val HEADER_MARGIN = 34.dp
private val HEADER_FADE = 28.dp

/** A result longer than this many lines is cut in the thread, with "Show all of it" under it. */
private const val RESULT_LINES = 40

/** How much of what cfg asked a result's card shows above it. */
private const val CARD_TITLE_CHARS = 240

@Composable
internal fun Thumbs(rated: Boolean?, onRate: (Boolean) -> Unit) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        for ((good, face, label) in listOf(Triple(true, "👍", "Good result"), Triple(false, "👎", "Bad result"))) {
            val chosen = rated == good
            Box(
                Modifier
                    .size(40.dp)
                    .clip(CircleShape)
                    .background(if (chosen) MaterialTheme.colorScheme.primary.copy(alpha = 0.28f) else DotColors.Raised)
                    .alpha(if (rated != null && !chosen) 0.35f else 1f)
                    .clickable(enabled = rated == null, role = Role.Button) { onRate(good) }
                    .semantics { contentDescription = label },
                contentAlignment = Alignment.Center,
            ) { Text(face, fontSize = 17.sp) }
        }
    }
}

@Composable
internal fun Chip(label: String, accent: Color, onClick: () -> Unit, modifier: Modifier = Modifier) {
    Text(
        label,
        color = accent,
        fontSize = 14.sp,
        fontWeight = FontWeight.SemiBold,
        modifier = modifier
            .clip(RoundedCornerShape(50))
            .background(DotColors.Raised)
            .clickable(role = Role.Button, onClick = onClick)
            .padding(horizontal = 16.dp, vertical = 9.dp),
    )
}

/** Three dots that take turns, and what Geegee is doing when it has said. */
@Composable
private fun WorkingRow(step: String) {
    val t = rememberInfiniteTransition(label = "typing")
    val phase by t.animateFloat(0f, 3f, infiniteRepeatable(tween(1_100), RepeatMode.Restart), label = "phase")
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.semantics { contentDescription = step.ifBlank { "Thinking" } }) {
        Row(
            Modifier.clip(RoundedCornerShape(22.dp)).background(DotColors.Bubble).padding(horizontal = 16.dp, vertical = 14.dp),
            horizontalArrangement = Arrangement.spacedBy(5.dp),
        ) {
            repeat(3) { i ->
                Box(Modifier.size(8.dp).alpha(if (phase.toInt() == i) 1f else 0.35f).clip(CircleShape).background(DotColors.Muted))
            }
        }
        if (step.isNotBlank()) {
            Spacer(Modifier.width(10.dp))
            Text(step, color = DotColors.Muted, fontSize = 13.sp)
        }
    }
}

@Composable
private fun TroubleRow(kind: ChatItem.Problem.Kind, onRetry: () -> Unit) {
    val words = when (kind) {
        ChatItem.Problem.Kind.NEEDS_KEY -> "I have no model to answer with yet. The phone's model file isn't here, and the laptop isn't linked."
        ChatItem.Problem.Kind.ALL_FAILED -> "I couldn't answer that just now."
        ChatItem.Problem.Kind.STOPPED -> "Stopped."
        ChatItem.Problem.Kind.UNEXPECTED -> "Something went wrong on my side. Your message is still here."
    }
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(words, color = DotColors.Danger, fontSize = 14.sp, modifier = Modifier.weight(1f))
        Spacer(Modifier.width(10.dp))
        Chip("Try again", MaterialTheme.colorScheme.primary, onRetry)
    }
}

/** The question that wants a yes: what would be done, and two buttons, the yes on top. */
@Composable
private fun AskCard(ask: DotAsk, onAllow: () -> Unit, onDeny: () -> Unit) {
    Column(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 12.dp, vertical = 6.dp)
            .clip(RoundedCornerShape(26.dp))
            .background(DotColors.Raised)
            .padding(18.dp)
            .semantics { liveRegion = LiveRegionMode.Polite },
    ) {
        Text(ask.title, color = DotColors.Text, fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
        if (ask.detail.isNotBlank()) {
            Spacer(Modifier.height(4.dp))
            Text(ask.detail, color = DotColors.Muted, fontSize = 15.sp, lineHeight = 21.sp, maxLines = 12, overflow = TextOverflow.Ellipsis)
        }
        Spacer(Modifier.height(14.dp))
        WideButton("Allow", Color.White, DotColors.Ink, onAllow)
        Spacer(Modifier.height(8.dp))
        WideButton("Deny", DotColors.Hairline, DotColors.Text, onDeny)
    }
}

@Composable
internal fun WideButton(label: String, background: Color, text: Color, onClick: () -> Unit, modifier: Modifier = Modifier) {
    Box(
        modifier
            .fillMaxWidth()
            .heightIn(min = 50.dp)
            .clip(RoundedCornerShape(50))
            .background(background)
            .clickable(role = Role.Button, onClick = onClick),
        contentAlignment = Alignment.Center,
    ) { Text(label, color = text, fontSize = 16.sp, fontWeight = FontWeight.SemiBold) }
}

/** In a call: mute and hang up. Work the laptop was given carries on after the call ends. */
@Composable
private fun CallBar(muted: Boolean, onMute: () -> Unit, onEnd: () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        WideButton(if (muted) "Unmute" else "Mute", if (muted) Color.White else DotColors.Raised, if (muted) DotColors.Ink else DotColors.Text, onMute, Modifier.weight(1f))
        WideButton("End call", DotColors.Danger, Color.White, onEnd, Modifier.weight(1f))
    }
}

@Composable
private fun Composer(name: String, accent: Color, inCall: Boolean, onSend: (String) -> Unit, onCall: () -> Unit, onMenu: () -> Unit) {
    var text by rememberSaveable { mutableStateOf("") }
    Row(
        Modifier
            .fillMaxWidth()
            .padding(start = 12.dp, end = 12.dp, top = 6.dp, bottom = 10.dp)
            .clip(RoundedCornerShape(28.dp))
            .background(DotColors.Raised)
            .padding(horizontal = 6.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        RoundButton("More", onMenu, background = Color.Transparent, size = 44.dp) {
            Icon(Icons.Filled.Add, contentDescription = null, tint = DotColors.Text)
        }
        BasicTextField(
            value = text,
            onValueChange = { text = it },
            modifier = Modifier.weight(1f).padding(horizontal = 4.dp, vertical = 10.dp),
            textStyle = BubbleText.copy(color = DotColors.Text),
            cursorBrush = SolidColor(accent),
            // Grows with what is typed, up to eight lines; then it scrolls.
            maxLines = 8,
            decorationBox = { field ->
                Box {
                    if (text.isEmpty()) Text("Message $name", color = DotColors.Muted, style = BubbleText)
                    field()
                }
            },
        )
        if (text.isBlank()) {
            // With nothing typed, the mic starts talking; in a call the header's button ends it.
            if (!inCall) RoundButton("Talk to $name", onCall, background = Color.Transparent, size = 44.dp) { MicGlyph(DotColors.Text) }
        } else {
            RoundButton("Send", { onSend(text.trim()); text = "" }, background = accent, size = 40.dp) { ArrowUpGlyph(DotColors.onAccent(accent)) }
            Spacer(Modifier.width(2.dp))
        }
    }
}
