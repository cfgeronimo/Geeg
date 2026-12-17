package app.geeg.router

import app.geeg.keys.ApiKey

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
    private val policy: RoutePolicy = RoutePolicy.CloudOnly,
) {
    init {
        require(clients.keys.containsAll(Provider.cloud)) { "Every cloud provider needs a client" }
    }

    /** [pick] is the provider the owner chose by hand; null lets the classifier choose. */
    suspend fun send(conversation: List<ChatMessage>, pick: Provider? = null): RouteResult {
        val attempts = mutableListOf<Attempt>()
        for (provider in policy.order(conversation, pick).filter { it in clients }) {
            val key = if (provider.needsKey) keys.keyFor(provider) else NO_KEY_NEEDED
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
            // Paid cloud models get only the newest message, never the earlier chat, and never a secret.
            val sent = if (provider in Provider.cloud) cloudSafe(conversation) else conversation
            if (sent == null) {
                attempts += Attempt(provider, Outcome.REFUSAL, "Not sent to ${provider.displayName}: it looks like a secret")
                continue
            }
            val model = models.modelFor(provider)
            app.geeg.providers.step(app.geeg.providers.Steps.asking(provider))
            when (val result = clients.getValue(provider).complete(model, sent, key)) {
                is ProviderResult.Success -> {
                    spend.record(provider, result.inputTokens, result.outputTokens)
                    return RouteResult.Answered(result.text, provider, result.model, attempts.toList())
                }
                is ProviderResult.Failure ->
                    attempts += Attempt(provider, outcomeOf(result.kind), result.safeMessage)
            }
        }
        val unset = setOf(Outcome.NO_KEY, Outcome.UNAVAILABLE)
        // Nothing is set up: a key is missing, or the phone model is not on the phone (with
        // RoutePolicy.PhoneOnly that is the only attempt). Either way the answer is in Settings.
        val notSetUp = attempts.any {
            it.outcome == Outcome.NO_KEY || (it.provider == Provider.ON_PHONE && it.outcome == Outcome.UNAVAILABLE)
        }
        return if (notSetUp && attempts.all { it.outcome in unset }) {
            RouteResult.NeedsKey
        } else {
            RouteResult.AllFailed(attempts.toList())
        }
    }

    /** The newest user message alone, or null when it looks like a secret (cfg: nothing personal to paid models). */
    private fun cloudSafe(conversation: List<ChatMessage>): List<ChatMessage>? {
        val latest = conversation.lastOrNull { it.role == ChatMessage.Role.USER } ?: return conversation
        if (app.geeg.mind.Secrets.looksSecret(latest.text)) return null
        return listOf(latest)
    }

    private fun outcomeOf(kind: ProviderResult.Failure.Kind): Outcome = when (kind) {
        ProviderResult.Failure.Kind.AUTH -> Outcome.AUTH
        ProviderResult.Failure.Kind.RATE_LIMIT -> Outcome.RATE_LIMIT
        ProviderResult.Failure.Kind.SERVER -> Outcome.SERVER
        ProviderResult.Failure.Kind.NETWORK -> Outcome.NETWORK
        ProviderResult.Failure.Kind.BAD_REQUEST -> Outcome.BAD_REQUEST
        ProviderResult.Failure.Kind.REFUSAL -> Outcome.REFUSAL
        ProviderResult.Failure.Kind.EMPTY -> Outcome.EMPTY
        ProviderResult.Failure.Kind.UNAVAILABLE -> Outcome.UNAVAILABLE
    }

    private companion object {
        /** Passed to the on-phone client, which needs no key and never reads it. */
        val NO_KEY_NEEDED = ApiKey("none")
    }
}
