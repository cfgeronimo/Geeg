package app.geeg.providers

import app.geeg.keys.ApiKey

/** Sends a conversation to one provider and waits for the whole answer. */
interface ChatClient {

    /**
     * Never throws for a provider or network problem; those come back as [ProviderResult.Failure].
     * Cancelling the caller stops the wait at once.
     */
    suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult
}
