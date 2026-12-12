package app.geeg.providers

import app.geeg.keys.ApiKey
import com.openai.models.responses.EasyInputMessage
import com.openai.models.responses.Response
import com.openai.models.responses.ResponseCreateParams
import com.openai.models.responses.ResponseInputItem
import java.time.Duration
import kotlinx.coroutines.future.await

/** ChatGPT through the official OpenAI SDK (Responses API). */
class ChatGptClient(
    private val baseUrl: String = OFFICIAL_BASE_URL,
    private val readTimeout: Duration = READ_TIMEOUT,
) : ChatClient {

    override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult =
        callWithOpenAiSdk(NAME, baseUrl, readTimeout, apiKey) { client ->
            toResult(client.responses().create(params(model, messages)).await(), model)
        }

    private fun params(model: String, messages: List<ChatMessage>): ResponseCreateParams =
        ResponseCreateParams.builder()
            .model(model)
            .instructions(SYSTEM_PROMPT)
            .maxOutputTokens(MAX_OUTPUT_TOKENS)
            // The whole conversation is sent each time, so OpenAI has no need to keep a copy.
            .store(false)
            .inputOfResponse(messages.map(::toInputItem))
            .build()

    private fun toInputItem(message: ChatMessage): ResponseInputItem {
        val role = when (message.role) {
            ChatMessage.Role.USER -> EasyInputMessage.Role.USER
            ChatMessage.Role.ASSISTANT -> EasyInputMessage.Role.ASSISTANT
        }
        return ResponseInputItem.ofEasyInputMessage(
            EasyInputMessage.builder().role(role).content(message.text).build(),
        )
    }

    private fun toResult(response: Response, model: String): ProviderResult {
        val parts = response.output().mapNotNull { it.message().orElse(null) }.flatMap { it.content() }
        if (parts.any { it.refusal().isPresent }) return refusalFailure(NAME)
        val text = parts.mapNotNull { it.outputText().orElse(null)?.text() }.joinToString("")
        if (text.isBlank()) return emptyFailure(NAME)
        val usage = response.usage().orElse(null)
        return ProviderResult.Success(text, usage?.inputTokens() ?: 0, usage?.outputTokens() ?: 0, model)
    }

    companion object {
        const val OFFICIAL_BASE_URL = "https://api.openai.com/v1"
        private const val NAME = "ChatGPT"
    }
}
