package app.geeg.router

import app.geeg.providers.Provider

/** What [ModelRouter.send] ended with. */
sealed interface RouteResult {

    /** [provider] answered. [attempts] lists the providers that were tried or skipped before it. */
    data class Answered(
        val text: String,
        val provider: Provider,
        val model: String,
        val attempts: List<Attempt>,
    ) : RouteResult

    /** No provider has an API key. */
    data object NeedsKey : RouteResult

    /** No provider answered. [attempts] has one entry per provider, in the order they were tried. */
    data class AllFailed(val attempts: List<Attempt>) : RouteResult
}

/** One provider that did not answer. [message] is plain words for the owner; it never holds a key. */
data class Attempt(val provider: Provider, val outcome: Outcome, val message: String) {
    enum class Outcome {
        NO_KEY,
        CAP_REACHED,
        AUTH,
        RATE_LIMIT,
        SERVER,
        NETWORK,
        BAD_REQUEST,
        REFUSAL,
        EMPTY,
        UNAVAILABLE,
    }
}
