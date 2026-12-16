package app.geeg.mind

import app.geeg.assist.AssistSettingsStore
import app.geeg.local.LOCAL_SYSTEM_PROMPT
import app.geeg.providers.ChatMessage

/**
 * Puts [Mind] in front of the chat and the call, behind two Settings switches (both off by default):
 * "Projects and memory" lets code answer project requests; "Smart conversation" swaps in [Persona]
 * and adds a short context message. The first system message stays fixed so the phone's prompt
 * cache keeps working; the context goes in a second one.
 */
class MindLayer(
    private val mind: Mind,
    private val switches: AssistSettingsStore,
    private val cues: Cues = Cues(),
    private val now: () -> Long = System::currentTimeMillis,
    private val lessons: Lessons? = null,
    private val memory: MemoryStore? = null,
    private val intentions: Intentions? = null,
    /** The laptop's search over memory and past chats (step 7.7); empty when away, slow or off. */
    private val recall: (suspend (String) -> List<LaptopRecall.Hit>)? = null,
    /** The personality that grows (step 7.4); part of "Smart conversation". */
    private val personality: Personality? = null,
) {
    /** The cue and trait lines that go with a hand-off to the laptop (step 7.3); empty while Smart conversation is off. */
    suspend fun handoffExtras(conversation: List<ChatMessage>, call: Boolean): Map<String, String> {
        if (!switches.get().smartConversation) return emptyMap()
        val cue = runCatching { cues.lines(conversation, now(), call).joinToString(" ").take(300) }.getOrDefault("")
        return buildMap {
            if (cue.isNotBlank()) put("cue", cue)
            personality?.let { p -> runCatching { p.wire() }.getOrNull()?.let { put("traits", it) } }
        }
    }

    private var reflectedDay = -1L

    /** The last question memory was searched for, and how deep that look went. */
    @Volatile private var lastMemoryQuestion: String? = null
    @Volatile private var lastDepth: LaptopRecall.Depth? = null
    @Volatile private var forceDeep = false

    /** True when the look for the turn being answered went deep, so a call can say so first. */
    @Volatile var lookingFurther = false
        private set

    /**
     * The memory lines for this turn. The question sorter picks no look, a quick look or a deep
     * one before anything is searched; the matches can still turn a quick look into a deep one.
     * "look further" looks again, deeply, into the last question. At most one search a turn.
     */
    private suspend fun recallLines(latest: String?): List<String> {
        lookingFurther = false
        val search = recall ?: return emptyList()
        if (latest == null) return emptyList()
        val again = LaptopRecall.askedToLookFurther(latest)
        val question = if (again) lastMemoryQuestion ?: return emptyList() else latest
        val look = if (again || forceDeep) LaptopRecall.Look.DEEP else LaptopRecall.sort(latest)
        if (look == LaptopRecall.Look.NONE) {
            lastMemoryQuestion = null
            lastDepth = null
            return emptyList()
        }
        val hits = runCatching { search(question) }.getOrDefault(emptyList())
        // Asked to look again: always deep. Otherwise the matches decide; a sure reranker beats the sorter's guess.
        val fromHits = LaptopRecall.depthFor(question, hits)
        val depth = when {
            again || forceDeep -> LaptopRecall.Depth.DEEP
            fromHits == LaptopRecall.Depth.ONE -> fromHits
            look == LaptopRecall.Look.DEEP -> LaptopRecall.Depth.DEEP
            else -> fromHits
        }
        lastMemoryQuestion = question
        lastDepth = depth
        val line = LaptopRecall.line(hits, depth) ?: return emptyList()
        lookingFurther = depth == LaptopRecall.Depth.DEEP
        return listOfNotNull(if (again) "cfg asked you to look further into: \"$question\"" else null, line)
    }

    /**
     * Step-by-step working only for a question the sorter marks hard ([app.geeg.tools.ThinkingPolicy]);
     * never in a call, for a command or for small talk, so those stay fast.
     */
    private fun stepsLine(latest: String?, call: Boolean): String? {
        latest ?: return null
        val thinking = app.geeg.tools.ThinkingPolicy.decide(latest, isToolOrCommand = false, inCall = call)
        if (!thinking.on) return null
        val percents = PERCENT.findAll(latest).count()
        return "This one is harder: work it out in two or three short steps first, check any numbers, then give the answer plainly." +
            // Batch 1: "20% off then 10% tax" came out as 8% less; it is 0.8 x 1.1 = 0.88, so 12% less.
            if (percents >= 2) " Apply each percent to the amount left after the one before (multiply, don't add)." else ""
    }

    /** The answer to [question] says Geeg doesn't know, after only a quick look: one deeper look is worth it. */
    fun deeperWouldHelp(question: String, answer: String): Boolean =
        lastDepth != null && lastDepth != LaptopRecall.Depth.DEEP && lastMemoryQuestion == question && LaptopRecall.soundsUnsure(answer)

    /** Runs [again] once with the look forced deep. */
    suspend fun <T> deeper(again: suspend () -> T): T {
        forceDeep = true
        return try { again() } finally { forceDeep = false }
    }

    /** A tool failed for [request] (called by the tools when "Projects and memory" is on). */
    suspend fun toolFailed(request: String, tool: String, said: String) {
        if (switches.get().projectsMemory) runCatching { lessons?.fromToolFailure(request, tool, said) }
    }

    /** Code's reply to a project request, or null to let the tools and the model answer. */
    suspend fun answer(conversation: List<ChatMessage>): String? {
        val latest = conversation.lastOrNull()?.takeIf { it.role == ChatMessage.Role.USER }?.text ?: return null
        if (!switches.get().projectsMemory) return null
        val lastAnswer = conversation.lastOrNull { it.role == ChatMessage.Role.ASSISTANT }?.text
        runCatching {
            lessons?.fromCorrection(conversation.dropLast(1).lastOrNull()?.takeIf { it.role == ChatMessage.Role.ASSISTANT }?.text, latest)
            val day = now() / (24 * 60 * 60 * 1000L)
            if (memory != null && day != reflectedDay) {
                reflectedDay = day
                Reflection.run(memory, now())
            }
        }
        val traits = personality
        if (switches.get().smartConversation && traits != null) {
            runCatching { traits.command(latest) }.getOrNull()?.let { return it }
            runCatching { traits.fromMessage(latest) }
        }
        intentions?.capture(latest)?.let { return it }
        val handled = synchronized(mind) { mind.handle(latest, lastAnswer)?.let { r -> r to mind.linkFor(r) } } ?: return null
        val (reply, link) = handled
        val memoryLink = when {
            reply.startsWith("Your projects") -> "\n[Open projects](geeg://projects)"
            reply.startsWith("Here's what I know") || reply.startsWith("Your ") -> "\n[Open memory](geeg://memory)"
            else -> ""
        }
        val due = intentions?.due().orEmpty()
        val withDue = if (due.isEmpty()) reply else "$reply Also, you asked me to remind you: ${due.joinToString("; ")}."
        return withDue + (link?.let { "\n$it" } ?: memoryLink)
    }

    /**
     * [reply] from the tools or a model, plus any reminder that has come due ("remind me … when I'm
     * home"), so a turn the tools answer still brings it up. A reply that asks a question (a confirm)
     * keeps the reminder for the next turn.
     */
    suspend fun withDue(reply: String): String {
        if (!switches.get().projectsMemory || reply.trimEnd().endsWith("?")) return reply
        val due = runCatching { intentions?.due() }.getOrNull().orEmpty()
        return if (due.isEmpty()) reply else "$reply Also, you asked me to remind you: ${due.joinToString("; ")}."
    }

    /**
     * The system messages for the phone model: [extraRules] are added after the base prompt. With
     * [takeDue] false (the warm-up, whose answer nobody reads) due reminders are left for a real turn.
     */
    suspend fun system(conversation: List<ChatMessage>, extraRules: String = "", takeDue: Boolean = true): List<String> {
        val s = switches.get()
        val base = (if (s.smartConversation) Persona.PROMPT else LOCAL_SYSTEM_PROMPT) +
            (if (extraRules.isEmpty()) "" else "\n$extraRules")
        if (!s.smartConversation) return listOf(base)
        val due = if (takeDue && conversation.isNotEmpty() && s.projectsMemory) intentions?.due().orEmpty() else emptyList()
        val latest = conversation.lastOrNull()?.takeIf { it.role == ChatMessage.Role.USER }?.text
        val recalled = if (s.projectsMemory) recallLines(latest) else emptyList()
        val lines = due.map { "First, in one short sentence, remind cfg (they asked you to): $it" } +
            listOfNotNull(runCatching { personality?.line() }.getOrNull()) +
            recalled +
            listOfNotNull(stepsLine(latest, call = extraRules.isNotEmpty())) +
            listOfNotNull(synchronized(mind) { mind.context(conversation) }) +
            cues.lines(conversation, now(), call = extraRules.isNotEmpty())
        return listOf(base, "Keep in mind (don't read this out):\n" + lines.joinToString("\n"))
    }
}

private val PERCENT = Regex("""\d+(?:\.\d+)?\s*(?:%|percent)""", RegexOption.IGNORE_CASE)
