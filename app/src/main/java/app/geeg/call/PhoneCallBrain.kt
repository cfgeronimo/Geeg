package app.geeg.call

import app.geeg.commands.CommandingRouter
import app.geeg.local.LOCAL_SYSTEM_PROMPT
import app.geeg.local.LocalEngine
import app.geeg.local.PhoneModel
import app.geeg.local.PhoneModelFiles
import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import app.geeg.router.RouteResult
import app.geeg.settings.SettingsStore

/** Spoken-call rules added to the local prompt: short, plain sentences, nothing to read out as symbols. */
const val CALL_RULES = "This is a live voice call with cfg, like talking to a friend on the phone. " +
    "Talk, don't write: one to three short spoken sentences, contractions, no lists, no markdown, no emoji. " +
    "React to what cfg said before answering when it fits (\"Oh nice\", \"Ugh, that's annoying\"). " +
    "If cfg is just chatting, chat back and share a thought; you may end with one short natural follow-up question, " +
    "but not every time. Never say \"How can I help\" or \"Is there anything else\". If you are unsure, say so briefly."

/** Said first when Geeg takes a deeper look at memory, so cfg isn't left in silence while it reads. */
const val LOOK_FURTHER_LEAD = "Let me look further. "

const val CALL_PROMPT = "$LOCAL_SYSTEM_PROMPT\n$CALL_RULES"

/**
 * The call's brain: the model on the phone, streamed, so Geeg can start speaking after the first
 * sentence. Without a phone model it falls back to the normal router and speaks the whole answer.
 */
class PhoneCallBrain(
    private val engine: LocalEngine,
    private val files: PhoneModelFiles,
    private val settings: SettingsStore,
    private val router: CommandingRouter,
    /** System messages for the call (persona and context when "Smart conversation" is on). */
    private val system: suspend (List<ChatMessage>) -> List<String> = { listOf(CALL_PROMPT) },
    /** Code's reply to a project request ("Projects and memory"), or null. */
    private val direct: suspend (List<ChatMessage>) -> String? = { null },
    /** True when the system messages just built hold a deeper look at memory. */
    private val lookingFurther: () -> Boolean = { false },
    /**
     * How many of the newest lines go into the prompt. Ten unless the caller keeps the prompt's start
     * still itself (app.geeg.dot.CallWindow), which needs room to grow.
     */
    private val maxTurns: () -> Int = { MAX_TURNS },
) : CallBrain {

    override suspend fun reply(history: List<ChatMessage>, onText: (String) -> Unit): String {
        direct(history)?.let { onText(it); return it }
        app.geeg.local.PhoneWarm.stop()
        val file = modelFile() ?: return fallback(history).also(onText)
        val messages = system(history)
        val lead = if (lookingFurther()) LOOK_FURTHER_LEAD.also(onText) else ""
        val prompt = prompt(messages, history, maxTurns())
        val start = System.nanoTime()
        var first = true
        return try {
            engine.chatStream(file, prompt, MAX_ANSWER_TOKENS) { piece ->
                if (first) {
                    first = false
                    CallLog.info("brain: first words after ${CallLog.since(start)} ms")
                }
                onText(piece)
            }.let { lead + it }.also { CallLog.info("brain: answer done after ${CallLog.since(start)} ms") }
        } catch (e: IllegalStateException) {
            CallLog.problem("brain failed", e)
            "The phone model had a problem. ${e.message ?: ""}".trim().also(onText)
        }
    }

    override suspend fun warmUp() {
        // The chat's warm-up gives way: the call's greeting must not wait behind it.
        app.geeg.local.PhoneWarm.stop()
        val file = modelFile() ?: return
        val start = System.nanoTime()
        // Kept on the phone's storage where the engine can: the next start of the app reads less.
        runCatching { engine.warmUpAndKeep(file, listOf("system" to system(emptyList()).first(), "user" to "hi")) }
            .onSuccess { CallLog.info("brain: warm after ${CallLog.since(start)} ms") }
            .onFailure { CallLog.problem("brain warm-up failed", it) }
    }

    /**
     * Reads [history] as the start of the next turn's prompt, with a stand-in for cfg's next line. The
     * engine keeps what it read, so that turn only has cfg's new line left to read before it answers.
     */
    override suspend fun readAhead(history: List<ChatMessage>) {
        val file = modelFile() ?: return
        val start = System.nanoTime()
        try {
            engine.warmUp(file, ahead(system(history), history, maxTurns()))
            CallLog.info("brain: read ahead in ${CallLog.since(start)} ms")
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: IllegalStateException) {
            CallLog.problem("brain: reading ahead failed", e)
        }
    }

    private suspend fun modelFile() = files.fileFor(PhoneModel.byId(settings.get(Provider.ON_PHONE).modelId))

    private suspend fun fallback(history: List<ChatMessage>): String =
        when (val result = router.send(history)) {
            is RouteResult.Answered -> result.text
            RouteResult.NeedsKey -> "The phone model isn't on the phone yet, and no other model is set up."
            is RouteResult.AllFailed -> "No model could answer just now."
        }

    companion object {
        private const val MAX_ANSWER_TOKENS = 200
        private const val MAX_TURNS = 10

        /** The prompt for a turn: the system messages, then the newest [maxTurns] lines of [history]. */
        internal fun prompt(system: List<String>, history: List<ChatMessage>, maxTurns: Int): List<Pair<String, String>> =
            app.geeg.local.PhonePrompt.build(
                system,
                history.takeLast(maxTurns).map { message ->
                    (if (message.role == ChatMessage.Role.USER) "user" else "assistant") to message.text
                },
            )

        /** What can be read before cfg's next line is known. */
        internal fun ahead(system: List<String>, history: List<ChatMessage>, maxTurns: Int): List<Pair<String, String>> =
            prompt(system, history + ChatMessage(ChatMessage.Role.USER, app.geeg.local.PhoneWarm.NEXT), maxTurns)
    }
}
