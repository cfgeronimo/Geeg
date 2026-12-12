package app.geeg.router

import app.geeg.keys.ApiKey
import app.geeg.keys.ApiKeyStore
import app.geeg.providers.Provider
import app.geeg.settings.SettingsStore
import app.geeg.spend.SpendGuard
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** Where the router gets a provider's API key. Null means no key is saved. */
fun interface KeySource {
    suspend fun keyFor(provider: Provider): ApiKey?
}

/** Where the router gets the model id to ask a provider for. */
fun interface ModelSource {
    suspend fun modelFor(provider: Provider): String
}

/** The daily cap check and the spend counter, as the router uses them. */
interface SpendLedger {
    suspend fun allows(provider: Provider): Boolean

    suspend fun record(provider: Provider, inputTokens: Long, outputTokens: Long)
}

/** Reads keys from the encrypted store, off the calling thread. */
class StoredKeys(
    private val store: ApiKeyStore,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) : KeySource {
    override suspend fun keyFor(provider: Provider): ApiKey? = withContext(io) { store.get(provider) }
}

/** Reads the model id from the settings. */
class StoredModels(private val settings: SettingsStore) : ModelSource {
    override suspend fun modelFor(provider: Provider): String = settings.get(provider).modelId
}

/** Checks the cap and books the cost through the [SpendGuard]. */
class GuardedSpend(private val guard: SpendGuard) : SpendLedger {
    override suspend fun allows(provider: Provider): Boolean = guard.allows(provider)

    override suspend fun record(provider: Provider, inputTokens: Long, outputTokens: Long) {
        guard.record(provider, inputTokens, outputTokens)
    }
}
