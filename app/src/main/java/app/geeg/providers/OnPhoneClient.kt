package app.geeg.providers

import app.geeg.keys.ApiKey
import app.geeg.local.LOCAL_SYSTEM_PROMPT
import app.geeg.local.LocalEngine
import app.geeg.local.LocalText
import app.geeg.local.PhoneModel
import app.geeg.local.PhoneModelFiles
import app.geeg.local.PhonePrompt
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
    /**
     * The system messages for [warm]: the same, except that it must not use up anything given once,
     * such as a due reminder, since nobody reads a warm-up's answer.
     */
    private val warmSystem: suspend (List<ChatMessage>) -> List<String> = system,
) : ChatClient {

    /**
     * Reads the start of the prompt [complete] would build for [messages] plus cfg's next message,
     * without answering, so that answer begins with the reading done. See [app.geeg.local.PhoneWarm].
     */
    suspend fun warm(model: String, messages: List<ChatMessage>) {
        val file = files.fileFor(PhoneModel.byId(model)) ?: return
        val next = messages + ChatMessage(ChatMessage.Role.USER, app.geeg.local.PhoneWarm.NEXT)
        engine.warmUp(file, PhonePrompt.build(warmSystem(next), recent(next).map { roleOf(it) to it.text }))
    }

    override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult {
        app.geeg.local.PhoneWarm.stop()
        val phoneModel = PhoneModel.byId(model)
        val file = files.fileFor(phoneModel)
            ?: return ProviderResult.Failure(
                ProviderResult.Failure.Kind.UNAVAILABLE,
                "${phoneModel.displayName} is not on the phone yet",
            )
        val prompt = PhonePrompt.build(system(messages), recent(messages).map { roleOf(it) to it.text })
        val startedAt = System.currentTimeMillis()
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
        app.geeg.diagnostics.PhoneSpeed.record(phoneModel.id, System.currentTimeMillis() - startedAt, LocalText.approxTokens(text).toInt())
        val inputTokens = prompt.sumOf { LocalText.approxTokens(it.second) }
        return ProviderResult.Success(text, inputTokens, LocalText.approxTokens(text), phoneModel.id)
    }

    private var anchor: ChatMessage? = null
    private var anchorIndex = -1

    /**
     * The newest messages that fit the phone's context, always including the latest one. The start
     * stays on the same message from turn to turn for as long as the window fits, so the beginning
     * of the prompt is unchanged and the engine's prompt cache holds. Only when the window is full
     * does the start jump forward, and then far enough to leave half the window free: one re-read
     * of half a window, then many cached turns again.
     */
    @Synchronized
    internal fun recent(messages: List<ChatMessage>): List<ChatMessage> {
        fun size(from: Int) = messages.subList(from, messages.size).sumOf { it.text.length }
        var start = anchorIndex
        val holds = start in messages.indices && messages[start] == anchor && size(start) <= MAX_PROMPT_CHARS
        if (!holds) {
            start = 0
            if (size(0) > MAX_PROMPT_CHARS) {
                while (start < messages.lastIndex && size(start) > MAX_PROMPT_CHARS / 2) start++
                // Begin on something cfg said, not in the middle of an exchange.
                while (start < messages.lastIndex && messages[start].role != ChatMessage.Role.USER) start++
            }
        }
        anchor = messages.getOrNull(start)
        anchorIndex = start
        // Still too big (one very long message): keep the newest that fit.
        val kept = ArrayDeque<ChatMessage>()
        var chars = 0
        for (message in messages.subList(start, messages.size).asReversed()) {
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

        /**
         * About 1,500 tokens of conversation (was 3,000): a cold read is about 30 s on the N30, not
         * 60 s. Older turns are covered by the memory reminder in the second system message.
         */
        const val MAX_PROMPT_CHARS = 6_000
    }
}
