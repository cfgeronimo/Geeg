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
const val CALL_PROMPT = "$LOCAL_SYSTEM_PROMPT\n" +
    "This is a live voice call. Answer in one to three short spoken sentences. " +
    "No lists, no markdown, no emoji. If you are unsure, say so briefly."

/**
 * The call's brain: the model on the phone, streamed, so Geeg can start speaking after the first
 * sentence. Without a phone model it falls back to the normal router and speaks the whole answer.
 */
class PhoneCallBrain(
    private val engine: LocalEngine,
    private val files: PhoneModelFiles,
    private val settings: SettingsStore,
    private val router: CommandingRouter,
) : CallBrain {

    override suspend fun reply(history: List<ChatMessage>, onText: (String) -> Unit): String {
        val model = PhoneModel.byId(settings.get(Provider.ON_PHONE).modelId)
        val file = files.fileFor(model) ?: return fallback(history).also(onText)
        val prompt = listOf("system" to CALL_PROMPT) + history.takeLast(MAX_TURNS).map { message ->
            (if (message.role == ChatMessage.Role.USER) "user" else "assistant") to message.text
        }
        return try {
            engine.chatStream(file, prompt, MAX_ANSWER_TOKENS, onText)
        } catch (e: IllegalStateException) {
            "The phone model had a problem. ${e.message ?: ""}".trim().also(onText)
        }
    }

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
