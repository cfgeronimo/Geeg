package app.geeg.ui.dot

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.geeg.dot.Conductor
import app.geeg.dot.DotJob
import app.geeg.ui.chat.richText
import java.time.ZoneId

/** A small picture for a job's state, in a soft square at the right of its row. */
private fun face(job: DotJob): String = when (job.state) {
    DotJob.State.WORKING -> "⏳"
    DotJob.State.WAITING_FOR_YES -> "✋"
    DotJob.State.DONE -> "✅"
    DotJob.State.FAILED -> "⚠️"
    DotJob.State.CANCELLED -> "🚫"
}

/** Two lines about a job for the list: where it is, or how its result begins. */
internal fun summary(job: DotJob, now: Long): String = when (job.state) {
    DotJob.State.WORKING -> "Working on it" + (job.progress.takeIf { it.isNotBlank() && it.any(Char::isDigit) }?.let { ": $it" } ?: "") + ". Started ${DotThread.timeLabel(job.startedAt, now, ZoneId.systemDefault())}."
    DotJob.State.WAITING_FOR_YES -> "Waiting for your yes before it starts."
    DotJob.State.DONE -> Conductor.speakable(job.text.orEmpty()).ifBlank { "It came back empty." }
    DotJob.State.FAILED -> "It didn't work." + (job.error?.let { " The laptop said: $it." } ?: "")
    DotJob.State.CANCELLED -> "Stopped."
}

@Composable
private fun TopRow(onBack: () -> Unit, centre: @Composable () -> Unit) {
    Box(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp)) {
        RoundButton("Back", onBack, Modifier.align(Alignment.TopStart)) {
            Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = null, tint = Color.White)
        }
        Box(Modifier.align(Alignment.TopCenter)) { centre() }
    }
}

/** What the laptop is doing and has done for cfg, newest first. A row opens the job. */
@Composable
fun DotActivityList(
    jobs: List<DotJob>,
    accent: Color,
    mood: DotThread.Mood,
    name: String,
    now: Long,
    onBack: () -> Unit,
    onOpen: (String) -> Unit,
    /** A laptop is linked for hand-offs. Without one this list stays empty and says why. */
    laptop: Boolean = true,
) {
    Column(Modifier.fillMaxSize().background(DotColors.Background).windowInsetsPadding(WindowInsets.safeDrawing)) {
        TopRow(onBack) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                DotAvatar(mood, accent, 76.dp, jobs = jobs.count { it.state == DotJob.State.WORKING })
                Text(name, color = DotColors.Text, fontSize = 20.sp, fontWeight = FontWeight.Bold)
            }
        }
        if (jobs.isEmpty()) {
            Text(
                if (laptop) "Nothing yet. Ask for research, a plan, a draft or some code, and it shows up here while the laptop works on it."
                else "Nothing here yet. $name answers everything right on the phone for now. Once a laptop is linked (Settings, Laptop hand-off), the bigger jobs you hand over show up here while it works on them.",
                color = DotColors.Muted,
                fontSize = 15.sp,
                textAlign = TextAlign.Center,
                modifier = Modifier.fillMaxWidth().padding(horizontal = 36.dp, vertical = 48.dp),
            )
        } else LazyColumn(Modifier.fillMaxSize()) {
            items(jobs.size) { i ->
                val job = jobs[i]
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clickable(role = Role.Button) { onOpen(job.id) }
                        .padding(horizontal = 20.dp, vertical = 16.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(job.title, color = DotColors.Text, fontSize = 17.sp, fontWeight = FontWeight.Medium, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                            if (!job.open && !job.told && job.state != DotJob.State.CANCELLED) {
                                Spacer(Modifier.width(8.dp))
                                Box(Modifier.size(8.dp).clip(CircleShape).background(accent))
                            }
                        }
                        Spacer(Modifier.height(4.dp))
                        Text(summary(job, now), color = DotColors.Muted, fontSize = 15.sp, lineHeight = 20.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                    Spacer(Modifier.width(14.dp))
                    Box(Modifier.size(48.dp).clip(RoundedCornerShape(12.dp)).background(DotColors.Raised), contentAlignment = Alignment.Center) {
                        Text(face(job), fontSize = 22.sp)
                    }
                }
                HorizontalDivider(color = DotColors.Hairline, modifier = Modifier.padding(horizontal = 20.dp))
            }
        }
    }
}

/** One job: what was asked, where it stands as a dated timeline, the whole result, and what cfg can do about it. */
@Composable
fun DotActivityJob(
    job: DotJob,
    now: Long,
    onBack: () -> Unit,
    onAllow: () -> Unit = {},
    onDeny: () -> Unit = {},
    onCancel: () -> Unit = {},
    onRate: (Boolean) -> Unit = {},
) {
    val zone = ZoneId.systemDefault()
    Column(Modifier.fillMaxSize().background(DotColors.Background).windowInsetsPadding(WindowInsets.safeDrawing)) {
        TopRow(onBack) {
            Box(Modifier.size(56.dp).clip(RoundedCornerShape(14.dp)).background(DotColors.Raised), contentAlignment = Alignment.Center) {
                Text(face(job), fontSize = 26.sp)
            }
        }
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp)) {
            Text(job.title, color = DotColors.Text, fontSize = 22.sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center, modifier = Modifier.fillMaxWidth())
            Spacer(Modifier.height(10.dp))
            Text(job.task, color = DotColors.Muted, fontSize = 16.sp, lineHeight = 22.sp)
            Spacer(Modifier.height(16.dp))
            HorizontalDivider(color = DotColors.Hairline)
            Spacer(Modifier.height(16.dp))
            Text("Progress", color = DotColors.Text, fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.height(12.dp))

            val finished = !job.open
            Step("Asked", DotThread.timeLabel(job.startedAt, now, zone), done = true, last = false)
            when (job.state) {
                DotJob.State.WAITING_FOR_YES -> Step("Waiting for your yes", "It would send, delete or change something.", done = false, last = true)
                DotJob.State.WORKING -> Step(
                    "The laptop is working on it",
                    job.progress.takeIf { it.isNotBlank() && it.any(Char::isDigit) } ?: "Started ${DotThread.timeLabel(job.startedAt, now, zone)}",
                    done = false, last = true,
                )
                DotJob.State.DONE -> Step("Done", DotThread.timeLabel(job.updatedAt, now, zone), done = true, last = true)
                DotJob.State.FAILED -> Step("It didn't work", job.error ?: DotThread.timeLabel(job.updatedAt, now, zone), done = true, last = true)
                DotJob.State.CANCELLED -> Step("Stopped", DotThread.timeLabel(job.updatedAt, now, zone), done = true, last = true)
            }
            Spacer(Modifier.height(8.dp))

            when (job.state) {
                DotJob.State.WAITING_FOR_YES -> {
                    WideButton("Allow", Color.White, DotColors.Ink, onAllow)
                    Spacer(Modifier.height(8.dp))
                    WideButton("Deny", DotColors.Hairline, DotColors.Text, onDeny)
                }
                DotJob.State.WORKING -> WideButton("Stop this job", DotColors.Raised, DotColors.Danger, onCancel)
                else -> Unit
            }
            if (finished && !job.text.isNullOrBlank()) {
                Spacer(Modifier.height(8.dp))
                val shape = RoundedCornerShape(20.dp)
                SelectionContainer {
                    Text(
                        richText(job.text),
                        color = DotColors.Text,
                        fontSize = 16.sp,
                        lineHeight = 23.sp,
                        modifier = Modifier.fillMaxWidth().clip(shape).background(DotColors.Card).border(1.dp, DotColors.Hairline, shape).padding(16.dp),
                    )
                }
                if (job.state == DotJob.State.DONE) {
                    Spacer(Modifier.height(12.dp))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(if (job.rated == null) "How was it?" else "Thanks, the laptop learns from that.", color = DotColors.Muted, fontSize = 14.sp, modifier = Modifier.weight(1f))
                        Thumbs(job.rated, onRate)
                    }
                }
            }
            Spacer(Modifier.height(28.dp))
        }
    }
}

/** One step of the timeline: a filled check when done, a turning ring while it is the current one. */
@Composable
private fun Step(title: String, detail: String, done: Boolean, last: Boolean) {
    Row {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            if (done) {
                Box(Modifier.size(24.dp).clip(CircleShape).background(Color.White), contentAlignment = Alignment.Center) {
                    Icon(Icons.Filled.Check, contentDescription = null, tint = DotColors.Ink, modifier = Modifier.size(16.dp))
                }
            } else {
                CircularProgressIndicator(Modifier.size(24.dp), color = MaterialTheme.colorScheme.primary, strokeWidth = 2.5.dp)
            }
            if (!last) {
                Canvas(Modifier.width(2.dp).height(34.dp)) {
                    drawLine(DotColors.Hairline, Offset(size.width / 2, 4f), Offset(size.width / 2, size.height - 4f), size.width)
                }
            }
        }
        Spacer(Modifier.width(14.dp))
        Column(Modifier.padding(bottom = if (last) 8.dp else 0.dp)) {
            Text(title, color = DotColors.Text, fontSize = 16.sp)
            Text(detail, color = DotColors.Muted, fontSize = 14.sp)
        }
    }
}

/** The menu behind the two-line button: the rest of the app, a fresh conversation, and Geegee's colour. */
@Composable
fun DotMenu(
    accentIndex: Int,
    onBack: () -> Unit,
    onActivity: () -> Unit,
    onMemory: (() -> Unit)?,
    onProjects: (() -> Unit)?,
    onSettings: () -> Unit,
    onNewConversation: () -> Unit,
    onAccent: (Int) -> Unit,
    /** The nicer, slower voice: whether its files are on the phone, whether it is picked, and the switch. */
    kokoroAvailable: Boolean = false,
    kokoro: Boolean = false,
    onKokoro: (Boolean) -> Unit = {},
    /** The newer hearing (speech-android) instead of Geeg's own. */
    soniqo: Boolean = false,
    onSoniqo: (Boolean) -> Unit = {},
    /** Opens the free brain's page; null hides the row. */
    onBrain: (() -> Unit)? = null,
) {
    Column(
        Modifier
            .fillMaxSize()
            .background(DotColors.Background)
            .windowInsetsPadding(WindowInsets.safeDrawing)
            .verticalScroll(rememberScrollState()),
    ) {
        TopRow(onBack) {
            Text("Geegee", color = DotColors.Text, fontSize = 20.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 10.dp))
        }
        Spacer(Modifier.height(8.dp))
        MenuRow("Activity", "Larger jobs: what is running and what came back", onActivity)
        onBrain?.let { MenuRow("Brain", "Free models for research, code and larger jobs", it) }
        onMemory?.let { MenuRow("Memory", "What Geegee remembers about you", it) }
        onProjects?.let { MenuRow("Projects", "Projects, their tasks and decisions", it) }
        MenuRow("Settings", "Switches, the phone's model and the laptop link", onSettings)
        MenuRow("New conversation", "Start fresh. The old one is kept.", onNewConversation)
        if (kokoroAvailable) {
            SwitchRow(
                "Nicer voice",
                "Kokoro sounds more natural but is slow to start each reply (about 3 seconds on this phone). Off: the quicker Piper voice. From the next call.",
                kokoro, onKokoro,
            )
        }
        SwitchRow(
            "Newer hearing",
            "Waits when you pause in the middle of a sentence. Off: Geeg's own hearing. From the next call.",
            soniqo, onSoniqo,
        )
        Spacer(Modifier.height(20.dp))
        Text("Colour", color = DotColors.Muted, fontSize = 14.sp, modifier = Modifier.padding(horizontal = 20.dp))
        Spacer(Modifier.height(10.dp))
        Row(Modifier.padding(horizontal = 20.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            DotColors.Accents.forEachIndexed { i, colour ->
                val chosen = i == accentIndex.mod(DotColors.Accents.size)
                Box(
                    Modifier
                        .size(44.dp)
                        .clip(CircleShape)
                        .background(if (chosen) Color.White else Color.Transparent)
                        .padding(3.dp)
                        .clip(CircleShape)
                        .background(colour)
                        .clickable(onClickLabel = DotColors.AccentNames[i], role = Role.RadioButton) { onAccent(i) },
                )
            }
        }
    }
}

/**
 * The free brain: its switch, a key for each free model service, and the service that needs none.
 * A saved key is never shown again; a row only says that one is saved.
 */
@Composable
fun DotBrain(
    state: app.geeg.agent.BrainSetup.State,
    onBack: () -> Unit,
    onSwitch: (Boolean) -> Unit,
    onKeyless: (Boolean) -> Unit,
    onKey: (app.geeg.agent.FreeProvider, String) -> Unit,
    onOpenLink: (String) -> Unit,
    onSight: (app.geeg.agent.ScreenSight) -> Unit = {},
) {
    var editing by remember { mutableStateOf<app.geeg.agent.FreeProvider?>(null) }
    Column(
        Modifier
            .fillMaxSize()
            .background(DotColors.Background)
            .windowInsetsPadding(WindowInsets.safeDrawing)
            .verticalScroll(rememberScrollState()),
    ) {
        TopRow(onBack) {
            Text("Brain", color = DotColors.Text, fontSize = 20.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 10.dp))
        }
        Spacer(Modifier.height(8.dp))
        SwitchRow(
            "Free cloud brain",
            "Research, code and larger jobs go to free model services on the internet, which are far stronger than the model on this phone. " +
                "Only the job itself is sent: nothing with a name you know, an address, a number or your own life in it. Talking stays on the phone.",
            state.on, onSwitch,
        )
        Spacer(Modifier.height(12.dp))
        Text("Free keys", color = DotColors.Muted, fontSize = 14.sp, modifier = Modifier.padding(horizontal = 20.dp))
        app.geeg.agent.FreeProvider.entries.filter { !it.keyless }.forEach { provider ->
            val saved = provider in state.saved
            MenuRow(
                provider.label + if (saved) "  ✓" else "",
                if (saved) "A key is saved. Tap to replace or remove it." else "Tap to paste a free key from ${provider.keyPage}",
            ) { editing = provider }
        }
        SwitchRow(
            "No-account service",
            "Kilo's gateway needs no key. Its model is weaker and its providers may keep what is sent, so it is only used when no key above works.",
            state.keyless, onKeyless,
        )
        Spacer(Modifier.height(12.dp))
        Text("What it may see on the screen", color = DotColors.Muted, fontSize = 14.sp, modifier = Modifier.padding(horizontal = 20.dp))
        Text(
            "For a task with several taps inside another app, the brain has to read that app's screen. " +
                "Anything that pays, sends or deletes still stops and asks you first.",
            color = DotColors.Muted, fontSize = 14.sp, modifier = Modifier.padding(horizontal = 20.dp, vertical = 4.dp),
        )
        app.geeg.agent.ScreenSight.entries.forEach { choice ->
            ChoiceRow(choice.title, choice.detail, chosen = state.sight == choice) { onSight(choice) }
        }
        Spacer(Modifier.height(12.dp))
        Text(
            "Which is asked first: hard thinking goes to Google's Gemini Helium, code to Kimi K3.1 Pro at NVIDIA, quick steps to Groq. " +
                "A service that is out of its free quota is skipped for ten minutes.",
            color = DotColors.Muted, fontSize = 14.sp, modifier = Modifier.padding(horizontal = 20.dp, vertical = 8.dp),
        )
    }
    editing?.let { provider ->
        var text by remember(provider) { mutableStateOf("") }
        androidx.compose.material3.AlertDialog(
            onDismissRequest = { editing = null },
            title = { Text("${provider.label} key") },
            text = {
                Column {
                    Text("Get a free key at ${provider.keyPage}, then paste it here. It is kept encrypted on this phone and not shown again.")
                    Spacer(Modifier.height(10.dp))
                    androidx.compose.material3.OutlinedTextField(value = text, onValueChange = { text = it }, singleLine = true, label = { Text("Key") })
                    androidx.compose.material3.TextButton(onClick = { onOpenLink("https://" + provider.keyPage) }) { Text("Open ${provider.keyPage}") }
                }
            },
            confirmButton = { androidx.compose.material3.TextButton(onClick = { onKey(provider, text); editing = null }, enabled = text.isNotBlank()) { Text("Save") } },
            dismissButton = {
                Row {
                    if (provider in state.saved) androidx.compose.material3.TextButton(onClick = { onKey(provider, ""); editing = null }) { Text("Remove") }
                    androidx.compose.material3.TextButton(onClick = { editing = null }) { Text("Cancel") }
                }
            },
        )
    }
}

/** One of a few choices; the chosen one carries a filled dot. */
@Composable
private fun ChoiceRow(title: String, detail: String, chosen: Boolean, onChoose: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clickable(role = Role.RadioButton, onClick = onChoose).padding(horizontal = 20.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        androidx.compose.material3.RadioButton(selected = chosen, onClick = null)
        Spacer(Modifier.size(12.dp))
        Column(Modifier.weight(1f)) {
            Text(title, color = DotColors.Text, fontSize = 17.sp, fontWeight = FontWeight.Medium)
            Text(detail, color = DotColors.Muted, fontSize = 14.sp)
        }
    }
}

@Composable
private fun SwitchRow(title: String, detail: String, on: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().clickable(role = Role.Switch) { onChange(!on) }.padding(horizontal = 20.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(title, color = DotColors.Text, fontSize = 17.sp, fontWeight = FontWeight.Medium)
            Text(detail, color = DotColors.Muted, fontSize = 14.sp)
        }
        Spacer(Modifier.width(12.dp))
        androidx.compose.material3.Switch(checked = on, onCheckedChange = null)
    }
    HorizontalDivider(color = DotColors.Hairline, modifier = Modifier.padding(horizontal = 20.dp))
}

@Composable
private fun MenuRow(title: String, detail: String, onClick: () -> Unit) {
    Column(Modifier.fillMaxWidth().clickable(role = Role.Button, onClick = onClick).padding(horizontal = 20.dp, vertical = 14.dp)) {
        Text(title, color = DotColors.Text, fontSize = 17.sp, fontWeight = FontWeight.Medium)
        Text(detail, color = DotColors.Muted, fontSize = 14.sp)
    }
    HorizontalDivider(color = DotColors.Hairline, modifier = Modifier.padding(horizontal = 20.dp))
}
