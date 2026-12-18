package app.geeg.agent

import app.geeg.tools.InstalledApp
import app.geeg.tools.ScreenMatch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** One thing on the screen that can be read or acted on. [index] is how the brain names it. */
data class ScreenItem(
    val index: Int,
    val text: String,
    val tappable: Boolean = false,
    val editable: Boolean = false,
    /** A box whose text is hidden: never typed into. */
    val password: Boolean = false,
    val checked: Boolean? = null,
)

/** What is on the screen now: the app in front and its items, top to bottom. */
data class ScreenLook(val packageName: String, val items: List<ScreenItem>)

/** The screen as the agent uses it (Geegee's accessibility service on the phone). */
interface ScreenView {
    /** Null while screen access is off. */
    fun look(): ScreenLook?
    fun tap(index: Int): Boolean
    fun type(index: Int, text: String): Boolean
    fun scroll(down: Boolean): Boolean
    fun back(): Boolean

    /** Brings [packageName] to the front. */
    fun open(packageName: String): Boolean

    /** True while the phone is asleep or shows its lock screen: nothing can be done on the screen then. */
    fun locked(): Boolean = false
}

/** A task inside one app: "open Chrome and search for cheap phones", "in Settings, turn on dark mode". */
data class ScreenTask(val app: InstalledApp, val goal: String) {
    companion object {
        private val OPEN_AND = Regex(
            """^(?:open|launch|start|pull up|bring up|go (?:to|on|into)|use)(?: up)? (?:the |my )?(.+?)(?: app)?,? and (?:then )?(.+)$""",
            RegexOption.IGNORE_CASE,
        )
        private val IN_APP = Regex("""^(?:in|on|inside|using|with) (?:the |my )?(.+?)(?: app)?,? (.+)$""", RegexOption.IGNORE_CASE)
        private val USE_TO = Regex("""^use (?:the |my )?(.+?)(?: app)? to (.+)$""", RegexOption.IGNORE_CASE)

        // The app, then what to do, with nothing between: speech recognisers drop the "and".
        private val OPEN_THEN = Regex("""^(?:open|launch|start|pull up|bring up|go (?:to|on|into))(?: up)? (?:the |my )?(.+)$""", RegexOption.IGNORE_CASE)
        private val JOINER = Regex("""^(?:and then|and|then|to) """, RegexOption.IGNORE_CASE)

        /** Null unless [said] names an app that is on the phone and something to do in it. */
        fun parse(said: String, apps: List<InstalledApp>, kind: (AppKind) -> InstalledApp? = { null }): ScreenTask? {
            val text = Said.tidy(said)
            for (pattern in listOf(OPEN_AND, USE_TO, IN_APP)) {
                val m = pattern.matchEntire(text) ?: continue
                val goal = m.groupValues[2].trim()
                if (goal.split(' ').size < 2) continue
                val app = app(m.groupValues[1], apps, kind) ?: continue
                return ScreenTask(app, goal)
            }
            // "open chrome search for cheap phones": the longest app name at the front that is on the phone.
            val rest = OPEN_THEN.matchEntire(text)?.groupValues?.get(1)?.split(' ') ?: return null
            for (n in minOf(3, rest.size - 2) downTo 1) {
                val goal = rest.drop(n).joinToString(" ").replace(JOINER, "").trim()
                if (goal.split(' ').size < 2) continue
                val app = app(rest.take(n).joinToString(" "), apps, kind) ?: continue
                return ScreenTask(app, goal)
            }
            return null
        }

        private fun app(name: String, apps: List<InstalledApp>, kind: (AppKind) -> InstalledApp?): InstalledApp? {
            val n = Said.norm(name)
            if (n.isEmpty() || n.split(' ').size > 3) return null
            apps.firstOrNull { Said.norm(it.label) == n }?.let { return it }
            AppKind.named(n)?.let(kind)?.let { return it }
            return PackageNames.find(n, apps)
        }
    }
}

/**
 * Carries out a task inside another app the way a person would: look at the screen, do one thing,
 * look again. Each step the brain gets the goal, the steps so far and the screen as numbered
 * lines, and answers with one action. Built on what the open-source phone agents found (PokeClaw,
 * Mobilerun, AndroidWorld's text agent): a text view of the screen with numbered items, a small set
 * of actions, a cap on steps, and stopping when nothing changes.
 *
 * What keeps it safe:
 * - the brain only sees the screen of an app cfg allows ([ScreenSight]; never messages, mail,
 *   passwords, wallet or banking);
 * - a tap on anything that pays, orders, sends or deletes waits for cfg's yes ([confirm]);
 * - it never types into a password box.
 */
class ScreenAgent(
    private val brain: Brain,
    private val view: ScreenView,
    private val sight: () -> ScreenSight,
    /** Asks cfg; true = his yes. */
    private val confirm: suspend (String) -> Boolean,
    /** The kind of an app ([AppKind]'s name) by its package, for [ScreenSight]. */
    private val kindOf: (String) -> String? = { null },
    private val pause: suspend (Long) -> Unit = { kotlinx.coroutines.delay(it) },
    /** Geegee's own package (and the like): in front only while the app that was asked for is still coming up. */
    private val own: Set<String> = emptySet(),
) {
    sealed interface Outcome {
        /** [said] is the brain's own sentence on what was done; [steps] what it did, in order. */
        data class Done(val said: String, val steps: List<String>) : Outcome
        data class Stopped(val why: String, val steps: List<String>) : Outcome
    }

    private data class Act(val action: String, val index: Int?, val text: String?, val direction: String?, val say: String?)

    suspend fun run(task: ScreenTask, progress: (String) -> Unit): Outcome {
        val steps = ArrayList<String>()
        if (sight() == ScreenSight.NONE) return Outcome.Stopped("Screen reading is switched off (Brain, in the menu), so I can only open ${task.app.label} for you.", steps)
        if (!sight().allows(task.app.packageName, kindOf(task.app.packageName))) {
            return Outcome.Stopped("I don't look at ${task.app.label}'s screen: what is on it stays on the phone.", steps)
        }
        if (view.locked()) return Outcome.Stopped("Your phone is locked, so I can't do that on its screen. Unlock it and ask me again.", steps)
        progress("Opening ${task.app.label}")
        if (!view.open(task.app.packageName)) return Outcome.Stopped("${task.app.label} wouldn't open.", steps)
        // The app takes a moment to come to the front; until then the screen is still Geegee's own.
        var front = false
        for (attempt in 1..OPEN_TRIES) {
            pause(OPEN_MS)
            val now = view.look() ?: return Outcome.Stopped("Screen access is off, so I can't see what I'm doing. Settings, Accessibility, Geegee turns it on.", steps)
            // Only the app itself counts: on the way there the launcher or the system's own windows pass by.
            if (now.packageName == task.app.packageName) { front = true; break }
        }
        if (!front) return Outcome.Stopped("${task.app.label} didn't come to the front, so I stopped.", steps)
        var lastAct: String? = null
        var repeats = 0
        var badReplies = 0
        var silences = 0
        for (step in 1..MAX_STEPS) {
            val look = view.look() ?: return Outcome.Stopped("Screen access is off, so I can't see what I'm doing. Settings, Accessibility, Geegee turns it on.", steps)
            // Another app came to the front (a link opened a browser, a share sheet): it must be allowed too.
            if (!sight().allows(look.packageName, kindOf(look.packageName))) {
                return Outcome.Stopped("That took me into an app whose screen I don't look at (${look.packageName}), so I stopped there.", steps)
            }
            // Room to think: a reasoning model spends tokens before its one line of JSON (N30, Dec 18: with 220
            // the answer came back empty).
            val reply = brain.ask(Purpose.REASON, prompt(task.goal, look, steps), maxTokens = STEP_TOKENS) as? BrainReply.Text
            if (reply == null) {
                // A free model now and then answers with nothing: once more, then the job says so.
                if (++silences >= 2) return Outcome.Stopped("The brain didn't answer, so I stopped.", steps)
                continue
            }
            silences = 0
            val act = parse(reply.text)
            val item = act?.index?.let { n -> look.items.firstOrNull { it.index == n } }
            // Not an action, or one that names nothing on this screen: asked once more, then the job stops.
            val usable = act != null && act.action in ACTIONS && (act.action !in ON_AN_ITEM || item != null) &&
                (act.action != "type" || item?.password == true || !act.text.isNullOrBlank())
            if (act == null || !usable) {
                if (++badReplies >= 2) return Outcome.Stopped("I couldn't work out the next step.", steps)
                continue
            }
            when (act.action) {
                "done" -> return Outcome.Done(act.say?.takeIf { it.isNotBlank() } ?: "Done.", steps)
                "stuck" -> return Outcome.Stopped(act.say?.takeIf { it.isNotBlank() } ?: "I got stuck.", steps)
            }
            val signature = "${act.action} ${act.index} ${act.text} ${act.direction}"
            repeats = if (signature == lastAct) repeats + 1 else 0
            lastAct = signature
            if (repeats >= MAX_REPEATS) return Outcome.Stopped("I kept trying the same thing and nothing changed, so I stopped.", steps)
            val line: String
            val worked: Boolean
            when (act.action) {
                "tap" -> {
                    val target = item!!
                    if (ScreenMatch.risky(target.text)) {
                        progress("Waiting for your yes: tap \"${target.text}\"")
                        if (!confirm("Tap \"${target.text}\" in ${task.app.label}?")) return Outcome.Stopped("Okay, I didn't tap \"${target.text}\".", steps)
                    }
                    line = "tapped \"${target.text}\""
                    worked = view.tap(target.index)
                }
                "type" -> {
                    val target = item!!
                    if (target.password) return Outcome.Stopped("That needs a password, which I never type. It's yours to enter.", steps)
                    line = "typed \"${act.text}\" into \"${target.text}\""
                    worked = view.type(target.index, act.text.orEmpty())
                }
                "scroll" -> {
                    val down = act.direction != "up"
                    line = "scrolled ${if (down) "down" else "up"}"
                    worked = view.scroll(down)
                }
                "back" -> { line = "went back"; worked = view.back() }
                else -> { line = "waited"; worked = true }
            }
            steps += if (worked) line else "$line (it didn't take)"
            progress("Step $step: ${steps.last()}")
            pause(STEP_MS)
        }
        return Outcome.Stopped("That took more steps than I allow myself ($MAX_STEPS), so I stopped.", steps)
    }

    private fun prompt(goal: String, look: ScreenLook, steps: List<String>): List<BrainMessage> {
        val screen = buildString {
            append("App on screen: ").append(look.packageName).append('\n')
            append("Screen:")
            look.items.take(MAX_ITEMS).forEach { item ->
                val kind = listOfNotNull(
                    "tap".takeIf { item.tappable }, "type".takeIf { item.editable && !item.password }, "password".takeIf { item.password },
                    item.checked?.let { if (it) "on" else "off" },
                ).joinToString(", ")
                append("\n[").append(item.index).append("] \"").append(item.text.take(MAX_TEXT)).append('"')
                if (kind.isNotEmpty()) append(" (").append(kind).append(')')
            }
        }
        val task = "Goal: " + Researcher.withoutCfg(goal) +
            (if (steps.isEmpty()) "" else "\nSteps so far:\n" + steps.mapIndexed { i, s -> "${i + 1}. $s" }.joinToString("\n"))
        // The screen of an app cfg allows is public text for this purpose, like a web page read for a job.
        return listOf(BrainMessage("system", RULES), BrainMessage("user", task), BrainMessage("user", screen, fromWeb = true))
    }

    companion object {
        const val MAX_STEPS = 12
        private const val STEP_TOKENS = 1_000
        private val ACTIONS = setOf("tap", "type", "scroll", "back", "wait", "done", "stuck")
        private val ON_AN_ITEM = setOf("tap", "type")
        private const val MAX_REPEATS = 2
        private const val MAX_ITEMS = 60
        private const val MAX_TEXT = 60
        private const val OPEN_MS = 1_500L
        private const val OPEN_TRIES = 6
        private const val STEP_MS = 1_500L

        private const val RULES =
            "You operate an Android phone for its user, one action at a time. You are given a goal, the steps taken so far and the screen as numbered lines. " +
                "Reply with one JSON object and nothing else:\n" +
                "{\"action\":\"tap\",\"index\":N}\n" +
                "{\"action\":\"type\",\"index\":N,\"text\":\"...\"}  (types into a box marked type, and submits it)\n" +
                "{\"action\":\"scroll\",\"direction\":\"down\"}  (or \"up\")\n" +
                "{\"action\":\"back\"}\n" +
                "{\"action\":\"wait\"}  (the screen is still loading)\n" +
                "{\"action\":\"done\",\"say\":\"one sentence on what was done or found\"}\n" +
                "{\"action\":\"stuck\",\"say\":\"one sentence on why it cannot be done\"}\n" +
                "Use only the numbers shown. Do only what the goal asks. Never enter a password or payment details. " +
                "When the goal is reached, reply done at once. Do not explain and do not think it over at length: answer with the JSON straight away."

        private fun parse(reply: String): Act? {
            val start = reply.indexOf('{')
            val end = reply.lastIndexOf('}')
            if (start < 0 || end <= start) return null
            val o = runCatching { Json.parseToJsonElement(reply.substring(start, end + 1)) as? JsonObject }.getOrNull() ?: return null
            fun s(name: String) = (o[name] as? JsonPrimitive)?.content
            val action = s("action")?.lowercase()?.trim() ?: return null
            return Act(action, s("index")?.toIntOrNull(), s("text"), s("direction")?.lowercase(), s("say"))
        }
    }
}
