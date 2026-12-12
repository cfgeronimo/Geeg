package app.geeg.settings

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import app.geeg.providers.Provider
import app.geeg.spend.Pricing
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

/** Model id, prices and daily cap per provider. Holds no secrets. Unset values fall back to [Defaults]. */
class SettingsStore(private val dataStore: DataStore<Preferences>) {

    val all: Flow<Map<Provider, ProviderSettings>> = dataStore.data.map { prefs ->
        Provider.entries.associateWith { read(prefs, it) }
    }

    suspend fun get(provider: Provider): ProviderSettings = all.first().getValue(provider)

    suspend fun set(provider: Provider, settings: ProviderSettings) {
        dataStore.edit { prefs ->
            prefs[modelKey(provider)] = settings.modelId.trim()
            prefs[inputPriceKey(provider)] = settings.pricing.inputMicrosPerMillion
            prefs[outputPriceKey(provider)] = settings.pricing.outputMicrosPerMillion
            prefs[capKey(provider)] = settings.dailyCapMicros
        }
    }

    private fun read(prefs: Preferences, provider: Provider): ProviderSettings {
        val defaults = Defaults.of(provider)
        return ProviderSettings(
            modelId = prefs[modelKey(provider)] ?: defaults.modelId,
            pricing = Pricing(
                inputMicrosPerMillion = prefs[inputPriceKey(provider)]
                    ?: defaults.pricing.inputMicrosPerMillion,
                outputMicrosPerMillion = prefs[outputPriceKey(provider)]
                    ?: defaults.pricing.outputMicrosPerMillion,
            ),
            dailyCapMicros = prefs[capKey(provider)] ?: defaults.dailyCapMicros,
        )
    }

    private fun modelKey(provider: Provider) = stringPreferencesKey("${provider.name}_model")
    private fun inputPriceKey(provider: Provider) = longPreferencesKey("${provider.name}_input_price")
    private fun outputPriceKey(provider: Provider) = longPreferencesKey("${provider.name}_output_price")
    private fun capKey(provider: Provider) = longPreferencesKey("${provider.name}_daily_cap")
}
