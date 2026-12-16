package app.geeg.providers

import app.geeg.keys.ApiKey
import app.geeg.local.LOCAL_SYSTEM_PROMPT
import app.geeg.local.LocalEngine
import app.geeg.local.LocalText
import app.geeg.local.PhoneModel
import app.geeg.local.PhoneModelFiles
import kotlin.coroutines.cancellation.CancellationException
import kotlin.coroutines.coroutineContext

/**
 * The abliterated model running on the phone itself. [model] is a [PhoneModel] id; the key is
 * ignored. A missing model file is [ProviderResult.Failure.Kind.UNAVAILABLE], so Auto moves on.
 */
class OnPhoneClient(
    private val engine: LocalEngine,
    private val files: PhoneModelFiles,
    /** The system messages for a conversation: the plain local prompt unless "Smart conversation" is on. */
    private val system: suspend (List<ChatMessage>) -> List<String> = { listOf(LOCAL_SYSTEM_PROMPT) },
) : ChatClient {

    override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult {
        val phoneModel = PhoneModel.byId(model)
        val file = files.fileFor(phoneModel)
            ?: return ProviderResult.Failure(
                ProviderResult.Failure.Kind.UNAVAILABLE,
                "${phoneModel.displayName} is not on the phone yet",
            )
        val prompt = system(messages).map { "system" to it } + recent(messages).map { roleOf(it) to it.text }
        val answer = try {
            val stream = coroutineContext[AnswerStream]
            step(Steps.READING)
            if (stream == null) {
                engine.chat(file, prompt, MAX_ANSWER_TOKENS)
            } else {
                engine.chatStream(file, prompt, MAX_ANSWER_TOKENS, stream.onText)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: IllegalStateException) {
            return ProviderResult.Failure(ProviderResult.Failure.Kind.SERVER, "The on-phone model failed: ${e.message}")
        }
        val text = LocalText.clean(answer)
        if (text.isEmpty()) return emptyFailure(NAME)
        val inputTokens = prompt.sumOf { LocalText.approxTokens(it.second) }
        return ProviderResult.Success(text, inputTokens, LocalText.approxTokens(text), phoneModel.id)
    }

    /** The newest messages that fit the phone's context, always including the latest one. */
    private fun recent(messages: List<ChatMessage>): List<ChatMessage> {
        val kept = ArrayDeque<ChatMessage>()
        var chars = 0
        for (message in messages.asReversed()) {
            if (kept.isNotEmpty() && chars + message.text.length > MAX_PROMPT_CHARS) break
            kept.addFirst(message)
            chars += message.text.length
        }
        val last = kept.last()
        if (last.text.length > MAX_PROMPT_CHARS) {
            kept[kept.lastIndex] = last.copy(text = last.text.takeLast(MAX_PROMPT_CHARS))
        }
        return kept.toList()
    }

    private fun roleOf(message: ChatMessage) = when (message.role) {
        ChatMessage.Role.USER -> "user"
        ChatMessage.Role.ASSISTANT -> "assistant"
    }

    companion object {
        private const val NAME = "The on-phone model"
        const val MAX_ANSWER_TOKENS = 512

        /** About 3,000 tokens of conversation, leaving room in a 4,096-token context. */
        const val MAX_PROMPT_CHARS = 9_000
    }
}
