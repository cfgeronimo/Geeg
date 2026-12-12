package app.geeg.providers

import app.geeg.keys.ApiKey
import com.openai.models.chat.completions.ChatCompletion
import com.openai.models.chat.completions.ChatCompletionCreateParams
import java.time.Duration
import kotlinx.coroutines.future.await

/**
 * DeepSeek through the official OpenAI SDK (Chat Completions), as DeepSeek's own docs say to do.
 */
class DeepSeekClient(
    private val baseUrl: String = OFFICIAL_BASE_URL,
    private val readTimeout: Duration = READ_TIMEOUT,
) : ChatClient {

    override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult =
        callWithOpenAiSdk(NAME, baseUrl, readTimeout, apiKey) { client ->
            toResult(client.chat().completions().create(params(model, messages)).await(), model)
        }

    private fun params(model: String, messages: List<ChatMessage>): ChatCompletionCreateParams {
        val builder = ChatCompletionCreateParams.builder()
            .model(model)
            .maxTokens(MAX_OUTPUT_TOKENS)
            .addSystemMessage(SYSTEM_PROMPT)
        for (message in messages) {
            when (message.role) {
                ChatMessage.Role.USER -> builder.addUserMessage(message.text)
                ChatMessage.Role.ASSISTANT -> builder.addAssistantMessage(message.text)
            }
        }
        return builder.build()
    }

    private fun toResult(response: ChatCompletion, model: String): ProviderResult {
        val choice = response.choices().firstOrNull() ?: return emptyFailure(NAME)
        val refused = choice.message().refusal().isPresent ||
            choice.finishReason() == ChatCompletion.Choice.FinishReason.CONTENT_FILTER
        if (refused) return refusalFailure(NAME)
        val text = choice.message().content().orElse("")
        if (text.isBlank()) return emptyFailure(NAME)
        val usage = response.usage().orElse(null)
        return ProviderResult.Success(text, usage?.promptTokens() ?: 0, usage?.completionTokens() ?: 0, model)
    }

    companion object {
        const val OFFICIAL_BASE_URL = "https://api.deepseek.com"
        private const val NAME = "DeepSeek"
    }
}
