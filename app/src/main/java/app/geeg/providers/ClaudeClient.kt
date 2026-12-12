package app.geeg.providers

import app.geeg.keys.ApiKey
import com.anthropic.client.AnthropicClientAsync
import com.anthropic.client.okhttp.AnthropicOkHttpClientAsync
import com.anthropic.core.LogLevel
import com.anthropic.core.Timeout
import com.anthropic.errors.AnthropicException
import com.anthropic.errors.AnthropicIoException
import com.anthropic.errors.AnthropicServiceException
import com.anthropic.models.messages.Message
import com.anthropic.models.messages.MessageCreateParams
import com.anthropic.models.messages.StopReason
import java.time.Duration
import kotlinx.coroutines.future.await

/** Claude through the official Anthropic SDK (Messages API). */
class ClaudeClient(
    private val baseUrl: String = OFFICIAL_BASE_URL,
    private val readTimeout: Duration = READ_TIMEOUT,
) : ChatClient {

    override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult {
        val client = newClient(apiKey)
        return try {
            toResult(client.messages().create(params(model, messages)).await(), model)
        } catch (e: AnthropicServiceException) {
            httpFailure(NAME, e.statusCode())
        } catch (e: AnthropicIoException) {
            networkFailure(NAME)
        } catch (e: AnthropicException) {
            unreadableFailure(NAME)
        } finally {
            client.close()
        }
    }

    private fun newClient(apiKey: ApiKey): AnthropicClientAsync =
        AnthropicOkHttpClientAsync.builder()
            .apiKey(apiKey.value)
            .baseUrl(baseUrl)
            .maxRetries(MAX_SDK_RETRIES)
            .timeout(Timeout.builder().connect(CONNECT_TIMEOUT).read(readTimeout).build())
            .logLevel(LogLevel.OFF)
            .build()

    private fun params(model: String, messages: List<ChatMessage>): MessageCreateParams {
        val builder = MessageCreateParams.builder()
            .model(model)
            .maxTokens(MAX_OUTPUT_TOKENS)
            .system(SYSTEM_PROMPT)
        for (message in messages) {
            when (message.role) {
                ChatMessage.Role.USER -> builder.addUserMessage(message.text)
                ChatMessage.Role.ASSISTANT -> builder.addAssistantMessage(message.text)
            }
        }
        return builder.build()
    }

    private fun toResult(response: Message, model: String): ProviderResult {
        if (response.stopReason().orElse(null) == StopReason.REFUSAL) return refusalFailure(NAME)
        val text = response.content().mapNotNull { it.text().orElse(null)?.text() }.joinToString("")
        if (text.isBlank()) return emptyFailure(NAME)
        val usage = response.usage()
        return ProviderResult.Success(text, usage.inputTokens(), usage.outputTokens(), model)
    }

    companion object {
        const val OFFICIAL_BASE_URL = "https://api.anthropic.com"
        private const val NAME = "Claude"
    }
}
