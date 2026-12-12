package app.geeg.providers

import app.geeg.providers.ProviderResult.Failure
import java.time.Duration

internal const val SYSTEM_PROMPT = "You are Geeg, a concise personal assistant."
internal const val MAX_OUTPUT_TOKENS = 4096L

/** The SDK's own retries. Kept low so the router can move on to the next provider quickly. */
internal const val MAX_SDK_RETRIES = 1

internal val CONNECT_TIMEOUT: Duration = Duration.ofSeconds(20)
internal val READ_TIMEOUT: Duration = Duration.ofSeconds(180)

internal fun httpFailure(providerName: String, status: Int): Failure = when {
    status == 401 || status == 403 -> Failure(Failure.Kind.AUTH, "$providerName rejected the API key")
    status == 429 -> Failure(Failure.Kind.RATE_LIMIT, "$providerName rate limit or quota reached")
    status >= 500 -> Failure(Failure.Kind.SERVER, "$providerName had a server problem (HTTP $status)")
    else -> Failure(Failure.Kind.BAD_REQUEST, "$providerName did not accept the request (HTTP $status)")
}

internal fun networkFailure(providerName: String): Failure =
    Failure(Failure.Kind.NETWORK, "Could not reach $providerName")

internal fun unreadableFailure(providerName: String): Failure =
    Failure(Failure.Kind.SERVER, "$providerName sent an answer Geeg could not read")

internal fun refusalFailure(providerName: String): Failure =
    Failure(Failure.Kind.REFUSAL, "$providerName declined to answer")

internal fun emptyFailure(providerName: String): Failure =
    Failure(Failure.Kind.EMPTY, "$providerName returned an empty answer")
