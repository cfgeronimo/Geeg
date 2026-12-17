package app.geeg.tools

import app.geeg.assist.RiskyAction

/**
 * Runs a spoken request through the tools:
 * 1. a pending tier C question is answered first (only a clear yes runs it);
 * 2. the rule table ([ToolRules]) may give a call straight away, with no model;
 * 3. otherwise the request's [ToolGroup] is picked and the model is asked, through [askModel], with
 *    only that group's tools and grammar; its reply is checked by [ToolRegistry.parse];
 * 4. tier C calls (and anything [RiskyAction] flags) are read back before they run.
 * [Outcome.NotATool] means the request is for the chat model instead.
 *
 * A read-back waits at most [confirmWindowMillis]. After that the question has lapsed: a late "yes"
 * (or anything else) is handled as a new request, so an old call never runs on a stray yes.
 */
class ToolRunner(
    private val registry: ToolRegistry,
    private val rules: ToolRules,
    /** Sends (prompt, grammar) to the phone model with thinking off; returns its text, or null. */
    private val askModel: suspend (prompt: String, grammar: String) -> String?,
) {
    /** The clock for [confirmWindowMillis]; tests replace it. */
    internal var now: () -> Long = System::currentTimeMillis
    internal var confirmWindowMillis: Long = CONFIRM_WINDOW_MILLIS

    sealed interface Outcome {
        data class Ran(val call: ToolCall, val result: ToolResult) : Outcome
        data class NeedsYes(val call: ToolCall, val question: String) : Outcome
        data class Cancelled(val spoken: String = "Okay, I won't.") : Outcome
        data object NotATool : Outcome
    }

    /** Set by the app: sends a film, show or media-server request to the linked laptop app; null answer = not handled. */
    var media: (suspend (String) -> String?)? = null

    private var pending: ToolCall? = null

    /** A routine's steps still to run once the pending question is answered. */
    private var afterPending: List<ToolCall> = emptyList()

    /** Called by a routine that stopped at a question: [rest] runs after the yes or no. */
    fun afterAnswer(rest: List<ToolCall>) { if (pending != null) afterPending = rest }

    /** Runs [rest] in order until one asks; that one's later steps wait for its answer. */
    private suspend fun runRest(rest: List<ToolCall>): String {
        val said = ArrayList<String>()
        for ((i, step) in rest.withIndex()) {
            when (val o = runCall(step)) {
                is Outcome.Ran -> said += o.result.spoken
                is Outcome.NeedsYes -> { said += o.question; afterAnswer(rest.drop(i + 1)); break }
                is Outcome.Cancelled -> said += o.spoken
                Outcome.NotATool -> Unit
            }
        }
        return said.joinToString(" ")
    }
    private var pendingSince = 0L

    val waitingForYes: Boolean get() = pending != null && !lapsed()

    /** [useModel] false = only the instant rule table (the voice call can't wait for a model-picked tool). */
    suspend fun handle(request: String, useModel: Boolean = true): Outcome {
        pending?.let { call ->
            val stale = lapsed()
            val rest = afterPending
            pending = null
            afterPending = emptyList()
            if (!stale) {
                if (RiskyAction.isYes(request)) {
                    val result = execute(call)
                    ToolActions.record(call.tool, registry[call.tool]?.tier(call.args), ran = true, confirmed = true)
                    val more = runRest(rest)
                    return Outcome.Ran(call, if (more.isBlank()) result else ToolResult(result.ok, "${result.spoken} $more", "${result.screen} $more"))
                }
                // Anything but a yes drops the call. A short reply is the answer ("no", "hmm"); a new
                // request ("what is 15 percent of 80") is cfg moving on, so it is handled as usual.
                // A "no" skips only that step: the rest of a routine still runs.
                if (!isNewRequest(request)) {
                    val more = runRest(rest)
                    return if (more.isBlank()) Outcome.Cancelled() else Outcome.Cancelled("Okay, I skipped that. $more")
                }
            }
        }
        app.geeg.providers.step(app.geeg.providers.Steps.TOOLS)
        val ruled = rules.matches(request).firstNotNullOfOrNull(registry::check)
        // Films, shows and the media server belong to the laptop app when it is linked (its own words come back).
        // "open moonfin and play X" matches the app.open rule, but it is a film request.
        val filmViaApp = ruled?.tool == "app.open" && app.geeg.laptop.LaptopCommands.isMedia(request) && PLAY_WORD.containsMatchIn(request)
        if ((ruled == null || filmViaApp) && (asksForVideo(request) || app.geeg.laptop.LaptopCommands.isMedia(request))) {
            media?.invoke(request.trim())?.let { return Outcome.Cancelled(it) }
        }
        // No phone tool plays video; the model would pick Spotify ("Playing movie on Spotify").
        if (ruled == null && asksForVideo(request)) return Outcome.Cancelled(VIDEO_REPLY)
        if (ruled != null) return gate(ruled, request)
        val picked = (if (useModel && !notATool(request)) viaModel(request) else null) ?: return Outcome.NotATool
        val outcome = gate(picked, request)
        // The model picked a look-up tool that couldn't use what it was given ("when is the bin day?"
        // sent to the date tool): that was a question, not a tool request, so the chat answers it.
        if (outcome is Outcome.Ran && !outcome.result.ok && registry[picked.tool]?.tier(picked.args) == Tier.A) {
            // Still a miss on the first try: the chat answers, but the answer path counts the failed tool.
            app.geeg.router.AnswerPath.toolFailed()
            return Outcome.NotATool
        }
        return outcome
    }

    /** Runs a call that is already known (rule table, learned shortcut or routine step) through the same gate. */
    suspend fun runCall(call: ToolCall, request: String = ""): Outcome {
        val checked = registry.check(call) ?: return Outcome.NotATool
        return gate(checked, request)
    }

    private val history = ArrayDeque<Pair<Long, ToolCall>>()

    /** Tools that ran and worked in the last [withinMillis], oldest first (for "save that as a routine"). */
    fun recentCalls(withinMillis: Long = 10 * 60 * 1000L, max: Int = 6): List<ToolCall> = synchronized(history) {
        val from = now() - withinMillis
        history.filter { it.first >= from }.map { it.second }.takeLast(max)
    }

    private fun remember(call: ToolCall, result: ToolResult) {
        if (!result.ok || call.tool == "routine.run") return
        synchronized(history) {
            history.addLast(now() to call)
            while (history.size > 20) history.removeFirst()
        }
    }

    private suspend fun gate(call: ToolCall, request: String): Outcome {
        val tool = registry[call.tool] ?: return Outcome.NotATool
        val risky = tool.tier(call.args) == Tier.C || (request.isNotBlank() && RiskyAction.needsConfirm(request) && tool.tier(call.args) != Tier.A)
        if (risky) {
            // Look up first, so the read-back names the real match and the yes runs on exactly it.
            val ready = when (val p = runCatching { tool.prepare(call.args) }.getOrElse { Prepared.Ready(call.args) }) {
                is Prepared.Stop -> return Outcome.Cancelled(p.spoken)
                is Prepared.Ready -> p
            }
            val held = call.copy(args = ready.args)
            pending = held
            pendingSince = now()
            ToolActions.record(call.tool, tool.tier(call.args), ran = false, confirmed = false)
            return Outcome.NeedsYes(held, ready.question ?: confirmText(tool, call))
        }
        return Outcome.Ran(call, execute(call)).also { ToolActions.record(call.tool, tool.tier(call.args), ran = true, confirmed = false) }
    }

    /** Each tool gets this long; a stuck tool must never freeze a reply ("Safe and measurable"). */
    internal var toolTimeoutMillis: Long = TOOL_TIMEOUT_MILLIS

    /** Called after every tool run: the call, its result and how long it took (the tool log). */
    var onRan: (ToolCall, ToolResult, Long) -> Unit = { _, _, _ -> }

    private suspend fun execute(call: ToolCall): ToolResult {
        val tool = registry[call.tool] ?: return ToolResult.failed("I don't have that tool.")
        app.geeg.providers.step(app.geeg.providers.Steps.forTool(call.tool))
        val start = System.nanoTime()
        val result = try {
            kotlinx.coroutines.withTimeoutOrNull(toolTimeoutMillis) { tool.run(call.args) }
                ?: ToolResult.failed("That took too long, so I stopped it.")
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: SecurityException) {
            ToolResult.failed("Android didn't allow that. Geeg may need a permission in Settings.")
        } catch (e: Exception) {
            ToolResult.failed("That didn't work.")
        }
        runCatching { onRan(call, result, (System.nanoTime() - start) / 1_000_000) }
        remember(call, result)
        return result
    }

    private suspend fun viaModel(request: String): ToolCall? {
        val group = pickGroup(request) ?: return null
        app.geeg.providers.step(app.geeg.providers.Steps.CHOOSING_TOOL)
        val prompt = registry.promptFor(group) + "\nRequest: " + request.trim()
        val reply = askModel(prompt, registry.grammarFor(group)) ?: return null
        return registry.parse(reply)
    }

    private fun pickGroup(request: String): ToolGroup? =
        ToolGroup.entries
            .map { it to it.keywords.findAll(request).toList() }
            .filter { it.second.isNotEmpty() && registry.inGroup(it.first).isNotEmpty() }
            // Most keyword hits wins; a tie goes to the group named first in the request
            // ("translate good morning to japanese" is INFO, not PHONE).
            .sortedWith(compareByDescending<Pair<ToolGroup, List<MatchResult>>> { it.second.size }.thenBy { it.second.first().range.first })
            .firstOrNull()?.first

    private fun isNewRequest(reply: String): Boolean =
        reply.trim().split(Regex("\\s+")).size >= 3 && !RiskyAction.soundsLikeAnAnswer(reply)

    private fun lapsed(): Boolean = now() - pendingSince > confirmWindowMillis

    private fun confirmText(tool: Tool, call: ToolCall): String {
        val what = call.args.values.joinToString(", ")
        return "Just to check: ${tool.name.replace('.', ' ')}${if (what.isBlank()) "" else " — $what"}. Yes or no?"
    }

    companion object {
        const val TOOL_TIMEOUT_MILLIS = 20_000L

        /** Chat, not a tool request, even with words like "day" or "time" in it. */
        private val SMALL_TALK = Regex(
            """^(?:hey |hi |yo |so )?(?:geeg,? )?(?:how (?:are|r) (?:you|u)|how'?s it going|how'?s (?:your|the) day|how was (?:your|ur) (?:day|night|weekend|morning)|what'?s up|how have you been|what are you up to|did you have a good (?:day|time))\b""",
            RegexOption.IGNORE_CASE,
        )
        /**
         * Asking Geeg to write, plan or explain something is a job for a model's own words, never a
         * model-picked tool ("Write a short plan for a beach day" once ran the calculator because of
         * "day"). Writing a note, text, email or reminder is still a tool.
         */
        private val COMPOSE = Regex(
            """^(?:hey |ok |okay )?(?:geeg,? )?(?:please |can you |could you |would you )*(?:(?:write|draft|compose|outline|brainstorm|plan|summari[sz]e|explain|describe|rewrite|proofread)\b(?! (?:(?:me|down) )?(?:a |an |the |my )?(?:quick |short |new )?(?:note|text|message|sms|email|mail|reminder|timer|alarm|event|appointment|screen|photo|picture|screenshot)\b)|(?:give|make|tell) me (?:a |an |some )?(?:short |quick |brief |good )?(?:plan|outline|summary|story|poem|essay|joke|ideas?)\b)""",
            RegexOption.IGNORE_CASE,
        )

        /** "play a movie", "put on the next episode", "watch a film on the tv" (but not "… on spotify"). */
        private val VIDEO = Regex(
            """^(?:hey |ok |okay )?(?:geeg,? )?(?:please |can you |could you |would you )*(?:play|put on|watch|start)\b(?!.*\bon spotify\b).*(?:\b(?:movie|film|episode|tv show|series|video)s?\b|\bon (?:the )?(?:tv|apple tv|jellyfin|moonfin)\b)""",
            RegexOption.IGNORE_CASE,
        )

        private val PLAY_WORD = Regex("""\b(play|watch|put on|resume|continue)\b""", RegexOption.IGNORE_CASE)

        /** Said when cfg asks for a movie or show: no Geeg tool can play video yet. */
        const val VIDEO_REPLY = "I can't play movies or shows yet. Open Moonfin on the Apple TV to pick one."

        fun asksForVideo(request: String): Boolean = VIDEO.containsMatchIn(request.trim())

        /** True when the request should never reach a model-picked tool. */
        fun notATool(request: String): Boolean =
            request.trim().let { SMALL_TALK.containsMatchIn(it) || COMPOSE.containsMatchIn(it) || WHEN_FACT.containsMatchIn(it) }

        /**
         * "when is the test bin day?": a question about a saved fact, not a date sum. The model sent it
         * to the date tool (about 15 s lost, 0.5 live check). Alarms, timers, calendar and weather still go to tools.
         */
        private val WHEN_FACT = Regex(
            """^(?:hey |ok |okay )?(?:geeg,? )?when(?:'s| is| was| are| were| do| does| did) (?!.*\b(?:alarms?|timers?|meetings?|calendar|events?|appointments?|sunrise|sunset|weather|rain|forecast)\b)""",
            RegexOption.IGNORE_CASE,
        )

        /** How long a read-back question stays open (2026-12-15 audit, critical fix C1). */
        const val CONFIRM_WINDOW_MILLIS = 60_000L
    }
}

/**
 * Every tool action the runner took, in order, for the test farm's result lines (batch 2: a tier C
 * action that ran without a yes fails a case as "acted before yes"). [ran] false = it is waiting
 * for a yes; [confirmed] true = it ran after cfg's yes. In memory only, cleared by the reader.
 */
object ToolActions {
    data class Action(val tool: String, val tier: String, val ran: Boolean, val confirmed: Boolean)

    private val actions = ArrayList<Action>()

    @Synchronized
    fun record(tool: String, tier: Tier?, ran: Boolean, confirmed: Boolean) {
        actions += Action(tool, tier?.name ?: "?", ran, confirmed)
        if (actions.size > 200) actions.removeAt(0)
    }

    /** Everything recorded since the last call, and clears it. */
    @Synchronized
    fun take(): List<Action> = actions.toList().also { actions.clear() }
}
