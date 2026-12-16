package app.geeg.providers

import app.geeg.keys.ApiKey
import com.openai.client.OpenAIClientAsync
import com.openai.client.okhttp.OpenAIOkHttpClientAsync
import com.openai.core.LogLevel
import com.openai.core.Timeout
import com.openai.errors.OpenAIException
import com.openai.errors.OpenAIIoException
import com.openai.errors.OpenAIServiceException
import java.time.Duration

/** Runs one call on a fresh OpenAI SDK client and turns the SDK's exceptions into failures. */
internal suspend fun callWithOpenAiSdk(
    providerName: String,
    baseUrl: String,
    readTimeout: Duration,
    apiKey: ApiKey,
    connectTimeout: Duration = CONNECT_TIMEOUT,
    ioFailure: () -> ProviderResult = { networkFailure(providerName) },
    maxRetries: Int = MAX_SDK_RETRIES,
    call: suspend (OpenAIClientAsync) -> ProviderResult,
): ProviderResult {
    val client = OpenAIOkHttpClientAsync.builder()
        .apiKey(apiKey.value)
        .baseUrl(baseUrl)
        .maxRetries(maxRetries)
        .timeout(Timeout.builder().connect(connectTimeout).read(readTimeout).build())
        .logLevel(LogLevel.OFF)
        .build()
    return try {
        call(client)
    } catch (e: OpenAIServiceException) {
        httpFailure(providerName, e.statusCode())
    } catch (e: OpenAIIoException) {
        ioFailure()
    } catch (e: OpenAIException) {
        unreadableFailure(providerName)
    } finally {
        client.close()
    }
}
