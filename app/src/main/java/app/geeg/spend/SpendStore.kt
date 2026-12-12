package app.geeg.spend

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.longPreferencesKey
import app.geeg.providers.Provider
import java.time.Clock
import java.time.LocalDate
import java.time.format.DateTimeParseException
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

/**
 * Money spent per provider per local calendar date, in micro-dollars. Every change is one DataStore
 * transaction, so concurrent calls cannot lose an update. The date comes from [clock] and its zone.
 */
class SpendStore(private val dataStore: DataStore<Preferences>, private val clock: Clock) {

    /** Today's spend for every provider. The date is read each time the stored data changes. */
    val today: Flow<Map<Provider, Long>> = dataStore.data.map { prefs ->
        val date = LocalDate.now(clock)
        Provider.entries.associateWith { prefs[key(it, date)] ?: 0L }
    }

    suspend fun spentToday(provider: Provider): Long = today.first().getValue(provider)

    /** Adds to today's total, which stops at Long.MAX_VALUE, and drops days older than 30 days. */
    suspend fun add(provider: Provider, micros: Long) {
        require(micros >= 0) { "spend must not be negative" }
        dataStore.edit { prefs ->
            val date = LocalDate.now(clock)
            val key = key(provider, date)
            val before = prefs[key] ?: 0L
            prefs[key] = if (micros > Long.MAX_VALUE - before) Long.MAX_VALUE else before + micros
            val oldest = date.minusDays(DAYS_KEPT)
            prefs.asMap().keys
                .filter { stored -> dateOf(stored)?.isBefore(oldest) ?: false }
                .forEach { prefs.remove(it) }
        }
    }

    suspend fun resetToday(provider: Provider) {
        dataStore.edit { it.remove(key(provider, LocalDate.now(clock))) }
    }

    private fun key(provider: Provider, date: LocalDate) =
        longPreferencesKey("${provider.name}$SEPARATOR$date")

    private fun dateOf(key: Preferences.Key<*>): LocalDate? =
        try {
            LocalDate.parse(key.name.substringAfter(SEPARATOR))
        } catch (e: DateTimeParseException) {
            null
        }

    private companion object {
        const val SEPARATOR = "|"
        const val DAYS_KEPT = 30L
    }
}
