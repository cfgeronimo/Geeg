package app.geeg.spend

import app.geeg.providers.Provider
import app.geeg.settings.SettingsStore

/** Checks the daily cap before a call and books the cost of a call after it. */
class SpendGuard(private val settings: SettingsStore, private val spend: SpendStore) {

    /** False once today's spend has reached the provider's cap. A cap of 0 blocks the provider. */
    suspend fun allows(provider: Provider): Boolean =
        spend.spentToday(provider) < settings.get(provider).dailyCapMicros

    /** Adds the cost of one finished call at the current prices and returns it in micro-dollars. */
    suspend fun record(provider: Provider, inputTokens: Long, outputTokens: Long): Long {
        val cost = settings.get(provider).pricing.costMicros(inputTokens, outputTokens)
        spend.add(provider, cost)
        return cost
    }
}
