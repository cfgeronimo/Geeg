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
const val CALL_RULES = "This is a live voice call. Answer in one to three short spoken sentences. " +
    "No lists, no markdown, no emoji. If you are unsure, say so briefly."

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
) : CallBrain {

    override suspend fun reply(history: List<ChatMessage>, onText: (String) -> Unit): String {
        direct(history)?.let { onText(it); return it }
        val file = modelFile() ?: return fallback(history).also(onText)
        val prompt = system(history).map { "system" to it } + history.takeLast(MAX_TURNS).map { message ->
            (if (message.role == ChatMessage.Role.USER) "user" else "assistant") to message.text
        }
        val start = System.nanoTime()
        var first = true
        return try {
            engine.chatStream(file, prompt, MAX_ANSWER_TOKENS) { piece ->
                if (first) {
                    first = false
                    CallLog.info("brain: first words after ${CallLog.since(start)} ms")
                }
                onText(piece)
            }.also { CallLog.info("brain: answer done after ${CallLog.since(start)} ms") }
        } catch (e: IllegalStateException) {
            CallLog.problem("brain failed", e)
            "The phone model had a problem. ${e.message ?: ""}".trim().also(onText)
        }
    }

    override suspend fun warmUp() {
        val file = modelFile() ?: return
        val start = System.nanoTime()
        runCatching { engine.warmUp(file, listOf("system" to system(emptyList()).first(), "user" to "hi")) }
            .onSuccess { CallLog.info("brain: warm after ${CallLog.since(start)} ms") }
            .onFailure { CallLog.problem("brain warm-up failed", it) }
    }

    private suspend fun modelFile() = files.fileFor(PhoneModel.byId(settings.get(Provider.ON_PHONE).modelId))

    private suspend fun fallback(history: List<ChatMessage>): String =
        when (val result = router.send(history)) {
            is RouteResult.Answered -> result.text
            RouteResult.NeedsKey -> "The phone model isn't on the phone yet, and no other model is set up."
            is RouteResult.AllFailed -> "No model could answer just now."
        }

    private companion object {
        const val MAX_ANSWER_TOKENS = 200
        const val MAX_TURNS = 10
    }
}
