package app.geeg.providers

/** What one call to a provider gave back. */
sealed interface ProviderResult {

    /** An answer. [model] is the model id the call asked for. */
    data class Success(
        val text: String,
        val inputTokens: Long,
        val outputTokens: Long,
        val model: String,
    ) : ProviderResult

    /** No answer. [safeMessage] is plain words written by the app; it never holds a key or a header. */
    data class Failure(val kind: Kind, val safeMessage: String) : ProviderResult {
        /** [UNAVAILABLE]: a local model that is not set up or not reachable right now. */
        enum class Kind { AUTH, RATE_LIMIT, SERVER, NETWORK, BAD_REQUEST, REFUSAL, EMPTY, UNAVAILABLE }
    }
}
