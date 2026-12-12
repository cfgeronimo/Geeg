package app.geeg.spend

import app.geeg.TestDataStore
import app.geeg.providers.Provider
import app.geeg.settings.Defaults
import app.geeg.settings.SettingsStore
import java.time.Duration
import java.time.ZoneId
import java.time.ZonedDateTime
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class SpendGuardTest {

    @get:Rule
    val settingsStorage = TestDataStore()

    @get:Rule
    val spendStorage = TestDataStore()

    private val clock = MutableClock(ZonedDateTime.of(2026, 12, 12, 12, 0, 0, 0, ZoneId.of("Europe/Amsterdam")))
    private val settings by lazy { SettingsStore(settingsStorage.dataStore) }
    private val spend by lazy { SpendStore(spendStorage.dataStore, clock) }
    private val guard by lazy { SpendGuard(settings, spend) }

    @Test
    fun allowsAFreshProvider() = runBlocking {
        assertTrue(guard.allows(Provider.CLAUDE))
    }

    @Test
    fun allowsOneMicroDollarUnderTheCap() = runBlocking {
        spend.add(Provider.CLAUDE, Defaults.DAILY_CAP_MICROS - 1)

        assertTrue(guard.allows(Provider.CLAUDE))
    }

    @Test
    fun blocksExactlyAtTheCap() = runBlocking {
        spend.add(Provider.CLAUDE, Defaults.DAILY_CAP_MICROS)

        assertFalse(guard.allows(Provider.CLAUDE))
    }

    @Test
    fun blocksOverTheCap() = runBlocking {
        spend.add(Provider.CLAUDE, Defaults.DAILY_CAP_MICROS + 1)

        assertFalse(guard.allows(Provider.CLAUDE))
    }

    @Test
    fun capsArePerProvider() = runBlocking {
        spend.add(Provider.CLAUDE, Defaults.DAILY_CAP_MICROS)

        assertTrue(guard.allows(Provider.CHATGPT))
        assertTrue(guard.allows(Provider.DEEPSEEK))
    }

    @Test
    fun aCapOfZeroBlocksTheProvider() = runBlocking {
        settings.set(Provider.DEEPSEEK, Defaults.of(Provider.DEEPSEEK).copy(dailyCapMicros = 0))

        assertFalse(guard.allows(Provider.DEEPSEEK))
    }

    @Test
    fun raisingTheCapAllowsAgain() = runBlocking {
        spend.add(Provider.CLAUDE, Defaults.DAILY_CAP_MICROS)

        settings.set(Provider.CLAUDE, Defaults.of(Provider.CLAUDE).copy(dailyCapMicros = 2_000_000))

        assertTrue(guard.allows(Provider.CLAUDE))
    }

    @Test
    fun aNewDayAllowsAgain() = runBlocking {
        spend.add(Provider.CLAUDE, Defaults.DAILY_CAP_MICROS)

        clock.now = clock.now.plus(Duration.ofHours(12))

        assertTrue(guard.allows(Provider.CLAUDE))
    }

    @Test
    fun resetAllowsAgain() = runBlocking {
        spend.add(Provider.CLAUDE, Defaults.DAILY_CAP_MICROS)

        spend.resetToday(Provider.CLAUDE)

        assertTrue(guard.allows(Provider.CLAUDE))
    }

    @Test
    fun recordBooksTheCostAtTheCurrentPrices() = runBlocking {
        val cost = guard.record(Provider.CLAUDE, inputTokens = 1_000, outputTokens = 500)

        assertEquals(14_000L, cost)
        assertEquals(14_000L, spend.spentToday(Provider.CLAUDE))
    }

    @Test
    fun recordUsesEditedPrices() = runBlocking {
        settings.set(
            Provider.CHATGPT,
            Defaults.of(Provider.CHATGPT).copy(pricing = Pricing(1_000_000, 3_000_000)),
        )

        assertEquals(4_000_000L, guard.record(Provider.CHATGPT, 1_000_000, 1_000_000))
    }

    @Test
    fun recordingUpToTheCapBlocksTheNextCall() = runBlocking {
        // 50,000 output tokens at 20.00/M is exactly 1.00 USD.
        guard.record(Provider.CLAUDE, inputTokens = 0, outputTokens = 49_999)
        assertTrue(guard.allows(Provider.CLAUDE))

        guard.record(Provider.CLAUDE, inputTokens = 0, outputTokens = 1)

        assertEquals(Defaults.DAILY_CAP_MICROS, spend.spentToday(Provider.CLAUDE))
        assertFalse(guard.allows(Provider.CLAUDE))
    }
}
