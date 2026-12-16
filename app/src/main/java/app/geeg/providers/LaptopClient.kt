package app.geeg.providers

import app.geeg.keys.ApiKey
import app.geeg.local.LOCAL_SYSTEM_PROMPT
import app.geeg.local.LocalText
import app.geeg.settings.Defaults
import com.openai.models.chat.completions.ChatCompletion
import com.openai.models.chat.completions.ChatCompletionCreateParams
import java.time.Duration
import kotlinx.coroutines.future.await

/** Whether the phone is on Wi-Fi now. The laptop is only tried on Wi-Fi (the home network). */
fun interface HomeNetwork {
    fun onWifi(): Boolean
}

/**
 * The bigger abliterated model on the laptop, through the Geeg hub's OpenAI-style endpoint. [apiKey]
 * is the hub's token. Not on Wi-Fi, or no answer within a few seconds, is
 * [ProviderResult.Failure.Kind.UNAVAILABLE], so Auto moves on to the cloud.
 */
class LaptopClient(
    private val network: HomeNetwork,
    private val hubUrl: String = Defaults.LAPTOP_HUB_URL,
    private val connectTimeout: Duration = CONNECT_TIMEOUT,
    private val readTimeout: Duration = READ_TIMEOUT,
    /** True for the laptop over USB (adb reverse to 127.0.0.1), which needs no Wi-Fi. */
    private val allowOffWifi: Boolean = false,
) : ChatClient {

    override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult {
        if (!network.onWifi() && !allowOffWifi) return unavailable("The laptop is only used on home Wi-Fi")
        // The cue and trait lines (Smart conversation) go with hand-offs to the laptop app.
        val extras = if (model.startsWith("geeg-")) {
            runCatching { app.geeg.laptop.HandoffMeta.extras?.invoke(messages, app.geeg.laptop.HandoffMeta.inCall) }.getOrNull().orEmpty()
        } else {
            emptyMap()
        }
        return callWithOpenAiSdk(
            NAME,
            "$hubUrl/v1",
            readTimeout,
            apiKey,
            connectTimeout = connectTimeout,
            ioFailure = { unavailable("Could not reach the laptop") },
            // The laptop app queues hand-offs itself and answers 503 when it is busy; asking again
            // would only queue a second copy, so the phone answers by itself instead.
            maxRetries = if (model.startsWith("geeg-")) 0 else MAX_SDK_RETRIES,
        ) { client ->
            toResult(client.chat().completions().create(params(model, messages, extras)).await(), model)
        }
    }

    private fun params(model: String, messages: List<ChatMessage>, extras: Map<String, String> = emptyMap()): ChatCompletionCreateParams {
        val builder = ChatCompletionCreateParams.builder()
            .model(model)
            .maxTokens(MAX_OUTPUT_TOKENS)
            .addSystemMessage(LOCAL_SYSTEM_PROMPT)
        // The laptop app sorts hand-offs by kind and difficulty (smallest model first, checked, then up).
        if (model.startsWith("geeg-")) {
            val asked = messages.lastOrNull { it.role == ChatMessage.Role.USER }?.text.orEmpty()
            builder.putAdditionalBodyProperty("geeg", com.openai.core.JsonValue.from(app.geeg.laptop.HandoffMeta.forRequest(asked, extras = extras)))
        }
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
        val text = LocalText.clean(choice.message().content().orElse(""))
        if (text.isBlank()) return emptyFailure(NAME)
        val usage = response.usage().orElse(null)
        // The Geeg Laptop app picks the machine and model for geeg-* names and reports the real one.
        val answered = if (model.startsWith("geeg-")) {
            val meta = response._additionalProperties()["geeg"]?.asObject()?.orElse(null)
            fun field(name: String) = meta?.get(name)?.asString()?.orElse(null)
            app.geeg.laptop.HandoffMeta.answeredBy(response.model().ifBlank { model }, null, field("checked_by"))
        } else {
            model
        }
        return ProviderResult.Success(text, usage?.promptTokens() ?: 0, usage?.completionTokens() ?: 0, answered)
    }

    private fun unavailable(message: String) =
        ProviderResult.Failure(ProviderResult.Failure.Kind.UNAVAILABLE, message)

    companion object {
        private const val NAME = "The laptop"
        val CONNECT_TIMEOUT: Duration = Duration.ofSeconds(3)
    }
}
