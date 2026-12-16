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
        // A memory question asks the laptop's search first; the phone's keyword matches below always stay.
        val search = recall
        val recalled = if (s.projectsMemory && search != null && latest != null && LaptopRecall.isMemoryQuestion(latest)) {
            runCatching { LaptopRecall.line(search(latest)) }.getOrNull()
        } else {
            null
        }
        val lines = due.map { "First, in one short sentence, remind cfg (they asked you to): $it" } +
            listOfNotNull(runCatching { personality?.line() }.getOrNull()) +
            listOfNotNull(recalled) +
            listOfNotNull(synchronized(mind) { mind.context(conversation) }) +
            cues.lines(conversation, now(), call = extraRules.isNotEmpty())
        return listOf(base, "Keep in mind (don't read this out):\n" + lines.joinToString("\n"))
    }
}
