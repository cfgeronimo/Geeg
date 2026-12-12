package app.geeg.router

import app.geeg.providers.ChatClient
import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import app.geeg.providers.ProviderResult
import app.geeg.router.Attempt.Outcome

/**
 * Sends a conversation to the best provider for it and falls back to the others when one cannot
 * answer. Cancelling the caller stops the running call; no other provider is tried after that.
 */
class ModelRouter(
    private val clients: Map<Provider, ChatClient>,
    private val keys: KeySource,
    private val models: ModelSource,
    private val spend: SpendLedger,
) {
    init {
        require(clients.keys.containsAll(Provider.entries)) { "Every provider needs a client" }
    }

    /** [pick] is the provider the owner chose by hand; null lets the classifier choose. */
    suspend fun send(conversation: List<ChatMessage>, pick: Provider? = null): RouteResult {
        val attempts = mutableListOf<Attempt>()
        for (provider in order(conversation, pick)) {
            val key = keys.keyFor(provider)
            if (key == null) {
                attempts += Attempt(provider, Outcome.NO_KEY, "${provider.displayName} has no API key")
                continue
            }
            if (!spend.allows(provider)) {
                attempts += Attempt(
                    provider,
                    Outcome.CAP_REACHED,
                    "${provider.displayName} reached today's spending cap",
                )
                continue
            }
            val model = models.modelFor(provider)
            when (val result = clients.getValue(provider).complete(model, conversation, key)) {
                is ProviderResult.Success -> {
                    spend.record(provider, result.inputTokens, result.outputTokens)
                    return RouteResult.Answered(result.text, provider, result.model, attempts.toList())
                }
                is ProviderResult.Failure ->
                    attempts += Attempt(provider, outcomeOf(result.kind), result.safeMessage)
            }
        }
        return if (attempts.all { it.outcome == Outcome.NO_KEY }) {
            RouteResult.NeedsKey
        } else {
            RouteResult.AllFailed(attempts.toList())
        }
    }

    /** The first choice, then the other providers in the fixed order Claude, ChatGPT, DeepSeek. */
    private fun order(conversation: List<ChatMessage>, pick: Provider?): List<Provider> {
        val first = pick ?: TaskClassifier.classify(conversation).firstChoice
        return listOf(first) + (Provider.entries - first)
    }

    private fun outcomeOf(kind: ProviderResult.Failure.Kind): Outcome = when (kind) {
        ProviderResult.Failure.Kind.AUTH -> Outcome.AUTH
        ProviderResult.Failure.Kind.RATE_LIMIT -> Outcome.RATE_LIMIT
        ProviderResult.Failure.Kind.SERVER -> Outcome.SERVER
        ProviderResult.Failure.Kind.NETWORK -> Outcome.NETWORK
        ProviderResult.Failure.Kind.BAD_REQUEST -> Outcome.BAD_REQUEST
        ProviderResult.Failure.Kind.REFUSAL -> Outcome.REFUSAL
        ProviderResult.Failure.Kind.EMPTY -> Outcome.EMPTY
    }
}
