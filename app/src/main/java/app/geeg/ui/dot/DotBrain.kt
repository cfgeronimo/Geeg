package app.geeg.ui.dot

import androidx.compose.foundation.background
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
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.geeg.agent.BrainModel
import app.geeg.agent.BrainProvider
import app.geeg.agent.BrainSetup
import app.geeg.agent.CloudBrain
import app.geeg.agent.Purpose
import app.geeg.agent.ScreenSight

/** What the Brain pages show beyond the saved settings: what each service last did, and the model lists fetched so far. */
data class BrainLive(
    val health: Map<BrainProvider, CloudBrain.Health> = emptyMap(),
    val models: Map<BrainProvider, List<BrainModel>> = emptyMap(),
    /** Services whose models are being fetched, and those being tested. */
    val listing: Set<BrainProvider> = emptySet(),
    val testing: Set<BrainProvider> = emptySet(),
    /** Services that would not list their models. */
    val unlisted: Set<BrainProvider> = emptySet(),
    /** What a service on the laptop last said about itself, and where its laptop is on the home network. */
    val homeLine: Map<BrainProvider, String> = emptyMap(),
    val homeAt: Map<BrainProvider, List<String>> = emptyMap(),
    /** Services on the laptop that are being looked for right now. */
    val looking: Set<BrainProvider> = emptySet(),
) {
    companion object {
        const val NOT_REACHED = "The laptop cannot be reached from here right now. It answers on the home Wi-Fi or on the cable, while it is on."
    }
}

/** "Kilo", not "Kilo, no account". */
private fun short(provider: BrainProvider) = provider.label.substringBefore(',')

/** The model a service answers with: cfg's own choice, or its first pick for thinking. */
private fun modelOf(provider: BrainProvider, state: BrainSetup.State): String =
    state.models[provider] ?: provider.models.getValue(Purpose.REASON).first()

/** What using a service costs, said after its model in the list of the ones in use. */
private fun billing(provider: BrainProvider) = when {
    provider.paid -> " · bills you per request"
    provider.home -> " · your plan, nothing billed"
    else -> ""
}

/** "Groq answered in 0.8 s", as a sentence. */
private fun said(provider: BrainProvider, health: CloudBrain.Health): String = "${short(provider)} ${health.words}."

@Composable
private fun Heading(text: String) {
    Spacer(Modifier.height(14.dp))
    Text(text, color = DotColors.Text, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(horizontal = 20.dp))
}

@Composable
private fun Note(text: String, color: Color = DotColors.Muted) {
    Text(text, color = color, fontSize = 14.sp, lineHeight = 20.sp, modifier = Modifier.padding(horizontal = 20.dp, vertical = 4.dp))
}

/**
 * The cloud brain: its switch, which service is in use (one tap swaps it), and every service
 * Geegee can ask. A service's own page has its key, its models and a test.
 */
@Composable
fun DotBrain(
    state: BrainSetup.State,
    live: BrainLive,
    onBack: () -> Unit,
    onSwitch: (Boolean) -> Unit,
    onKeyless: (Boolean) -> Unit,
    /** null = automatic. */
    onPick: (BrainProvider?) -> Unit,
    onService: (BrainProvider) -> Unit,
    onSight: (ScreenSight) -> Unit = {},
) {
    val usable = state.usable
    val picked = state.picked?.takeIf { it in usable }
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
            "Cloud brain",
            "Research, code and larger jobs go to model services on the internet, which are far stronger than the model on this phone. " +
                "Only the job itself is sent: nothing with a name you know, an address, a number or your own life in it. Talking stays on the phone.",
            state.on, onSwitch,
        )

        Heading("In use")
        Note("Tap one to swap. Saying \"next brain\" moves on to the next one, and \"use Gemini as your brain\" picks one by name.")
        ChoiceRow(
            "Automatic",
            "The free services, the strongest first. One that is out of its allowance is skipped. Nothing that bills you.",
            chosen = picked == null,
        ) { onPick(null) }
        usable.forEach { provider ->
            val health = live.health[provider]
            ChoiceRow(
                short(provider),
                modelOf(provider, state) + billing(provider) + (health?.let { "\n" + said(provider, it) } ?: ""),
                chosen = picked == provider,
            ) { onPick(provider) }
        }
        if (usable.isEmpty()) Note("None is ready yet: add a key below, or switch the no-account service on.")

        Heading("Your Claude plan")
        Note("Claude on your own subscription, asked through Claude Code on the laptop. Never used unless you pick it above.")
        BrainProvider.entries.filter { it.home }.forEach { provider -> ServiceRow(provider, state, onService) }

        Heading("Free with a key")
        Note("Each has its own free allowance. A key takes a minute to get; its page has the link.")
        BrainProvider.entries.filter { !it.keyless && !it.onlyPicked }.forEach { provider -> ServiceRow(provider, state, onService) }

        Heading("Free, no account")
        SwitchRow(
            "No-account service",
            "Kilo's gateway needs no key. Its models are weaker and may learn from what is sent, so on automatic it comes last.",
            state.keyless, onKeyless,
        )
        BrainProvider.entries.filter { it.keyless }.forEach { provider -> ServiceRow(provider, state, onService) }

        Heading("Paid, with your own key")
        Note("Never used unless you pick one above.")
        BrainProvider.entries.filter { it.paid }.forEach { provider -> ServiceRow(provider, state, onService) }

        Heading("What it may see on the screen")
        Note(
            "For a task with several taps inside another app, the brain has to read that app's screen. " +
                "Anything that pays, sends or deletes still stops and asks you first.",
        )
        ScreenSight.entries.forEach { choice ->
            ChoiceRow(choice.title, choice.detail, chosen = state.sight == choice) { onSight(choice) }
        }
        Spacer(Modifier.height(24.dp))
    }
}

@Composable
private fun ServiceRow(provider: BrainProvider, state: BrainSetup.State, onService: (BrainProvider) -> Unit) {
    val ready = provider in state.usable
    MenuRow(
        short(provider) + if (ready) "  ✓" else "",
        when {
            provider.home && ready -> "Nothing is billed. Linked to the laptop."
            provider.home -> "Nothing is billed. Not linked to the laptop yet."
            provider.keyless && !state.keyless -> provider.allowance + ". Off."
            provider.keyless -> provider.allowance + "."
            ready -> provider.allowance + ". A key is saved."
            else -> provider.allowance + ". Tap to add a key."
        },
    ) { onService(provider) }
}

/** One service: its key, a test, and which of its models answers. A saved key is never shown again. */
@Composable
fun DotBrainService(
    provider: BrainProvider,
    state: BrainSetup.State,
    live: BrainLive,
    onBack: () -> Unit,
    onKey: (BrainProvider, String) -> Unit,
    onKeyless: (Boolean) -> Unit,
    onPick: (BrainProvider?) -> Unit,
    /** null = the service's own picks. */
    onModel: (BrainProvider, String?) -> Unit,
    onTest: (BrainProvider) -> Unit,
    onListModels: (BrainProvider) -> Unit,
    onOpenLink: (String) -> Unit,
    /** Looks for a service on the laptop and asks how it is. */
    onHome: (BrainProvider) -> Unit = {},
) {
    val ready = provider in state.usable
    val saved = provider in state.saved
    val picked = state.picked == provider && ready
    val accent = MaterialTheme.colorScheme.primary
    var editing by remember { mutableStateOf(false) }
    var filter by remember(provider) { mutableStateOf("") }
    // Its models are listed as soon as it can be asked.
    LaunchedEffect(provider, ready) {
        if (ready && provider.home) onHome(provider)
        if (ready && provider.lists) onListModels(provider)
    }

    Column(
        Modifier
            .fillMaxSize()
            .background(DotColors.Background)
            .windowInsetsPadding(WindowInsets.safeDrawing)
            .verticalScroll(rememberScrollState()),
    ) {
        TopRow(onBack) {
            Text(short(provider), color = DotColors.Text, fontSize = 20.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 10.dp))
        }
        Spacer(Modifier.height(8.dp))
        Note(provider.allowance + ".")
        if (provider.note.isNotBlank()) Note(provider.note)

        Heading(if (provider.keyless) "Access" else if (provider.home) "Laptop" else "Key")
        when {
            provider.home -> {
                val at = live.homeAt[provider].orEmpty()
                Note(
                    if (saved) "Linked to the laptop" + (if (at.isEmpty()) "" else ", at ${at.joinToString(" and ")} and over the cable") + ". The link is kept encrypted on this phone."
                    else "Not linked yet. On the laptop, run tools\\geegee-claude-link.ps1 with this phone on the cable. Nothing has to be typed here.",
                )
                if (saved) {
                    val line = if (provider in live.looking) "Looking for the laptop…" else live.homeLine[provider]
                    if (line != null) Note(line, color = if (line == BrainLive.NOT_REACHED) DotColors.Danger else DotColors.Text)
                    Row(Modifier.padding(horizontal = 20.dp, vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Chip("Check the laptop", accent, { onHome(provider) })
                        Chip("Unlink", DotColors.Danger, { onKey(provider, "") })
                    }
                }
            }
            provider.keyless -> {
                Note(if (state.keyless) "Needs no key. The no-account switch is on." else "Needs no key, but the no-account switch is off.")
                if (!state.keyless) Row(Modifier.padding(horizontal = 20.dp, vertical = 6.dp)) { Chip("Switch it on", accent, { onKeyless(true) }) }
            }
            else -> {
                Note(if (saved) "A key is saved, encrypted on this phone. It is not shown again." else "No key yet. Get one at ${provider.keyPage}, then paste it here.")
                if (provider.keyHint.isNotBlank()) Note(provider.keyHint)
                // Two rows: three buttons side by side do not fit a phone's width.
                Row(Modifier.padding(horizontal = 20.dp, vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Chip(if (saved) "Replace the key" else "Paste a key", accent, { editing = true })
                    if (saved) Chip("Remove", DotColors.Danger, { onKey(provider, "") })
                }
                Row(Modifier.padding(horizontal = 20.dp, vertical = 2.dp)) {
                    Chip("Open ${provider.keyPage.substringBefore('/')}", accent, { onOpenLink("https://" + provider.keyPage) })
                }
            }
        }

        if (ready) {
            Heading("Use")
            Row(Modifier.padding(horizontal = 20.dp, vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (picked) Chip("In use  ✓", DotColors.Muted, {}) else Chip("Use ${short(provider)}", accent, { onPick(provider) })
                Chip(if (provider in live.testing) "Testing…" else "Test it", accent, { onTest(provider) })
            }
            if (picked) Note("Larger jobs go here first. If it cannot answer, the free services take over.")
            live.health[provider]?.let { health ->
                Note(said(provider, health) + (health.model?.let { " Model: $it." } ?: ""), color = if (health.ok) DotColors.Text else DotColors.Danger)
            }

            Heading("Model")
            val own = provider.models.getValue(Purpose.REASON).first().let { think ->
                val quick = provider.models.getValue(Purpose.QUICK).first()
                if (quick == think) think else "$think for thinking and code, $quick for quick steps"
            }
            val chosen = state.models[provider]
            ChoiceRow("Its usual one", own, chosen = chosen == null) { onModel(provider, null) }
            // A service with no list to ask for offers the models it is known to give away.
            val listed = if (provider.lists) live.models[provider] else provider.models.values.flatten().distinct().map { BrainModel(it) }
            when {
                listed == null && provider in live.listing -> Note("Asking ${short(provider)} which models it has…")
                listed == null && provider in live.unlisted -> Note("It would not list its models just now.")
                listed != null -> {
                    // A model cfg chose that the list no longer has still shows, so he sees what is set.
                    val all = if (chosen != null && listed.none { it.id == chosen }) listOf(BrainModel(chosen)) + listed else listed
                    if (all.size > FILTER_FROM) FilterField(filter) { filter = it }
                    val shown = if (filter.isBlank()) all else all.filter { m -> filter.trim().lowercase() in (m.id + " " + m.name.orEmpty()).lowercase() }
                    // Said per model only where they differ; where all of them do, the service's own note says it once.
                    val allLearn = listed.isNotEmpty() && listed.all { it.trains == true }
                    shown.forEach { model ->
                        ChoiceRow(
                            model.id,
                            listOfNotNull(model.name, "May learn from what is sent".takeIf { model.trains == true && !allLearn }).joinToString(" · "),
                            chosen = chosen == model.id,
                        ) { onModel(provider, model.id) }
                    }
                    if (shown.isEmpty()) Note("No model of its list matches that.")
                }
            }
        }
        Spacer(Modifier.height(24.dp))
    }

    if (editing) {
        var text by remember(provider) { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { editing = false },
            title = { Text("${short(provider)} key") },
            text = {
                Column {
                    Text(
                        "Paste the key from ${provider.keyPage}. It is kept encrypted on this phone and not shown again." +
                            if (provider.keyHint.isBlank()) "" else " " + provider.keyHint,
                    )
                    Spacer(Modifier.height(10.dp))
                    OutlinedTextField(value = text, onValueChange = { text = it }, singleLine = true, label = { Text("Key") })
                }
            },
            confirmButton = { TextButton(onClick = { onKey(provider, text); editing = false }, enabled = text.isNotBlank()) { Text("Save") } },
            dismissButton = { TextButton(onClick = { editing = false }) { Text("Cancel") } },
        )
    }
}

/** A long model list gets a box to narrow it down. */
@Composable
private fun FilterField(text: String, onChange: (String) -> Unit) {
    val style = TextStyle(fontSize = 16.sp, color = DotColors.Text)
    BasicTextField(
        value = text,
        onValueChange = onChange,
        singleLine = true,
        textStyle = style,
        cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp, vertical = 8.dp)
            .clip(RoundedCornerShape(50))
            .background(DotColors.Raised)
            .padding(horizontal = 16.dp, vertical = 12.dp),
        decorationBox = { field ->
            Box {
                if (text.isEmpty()) Text("Find a model", style = style.copy(color = DotColors.Muted))
                field()
            }
        },
    )
}

private const val FILTER_FROM = 12
