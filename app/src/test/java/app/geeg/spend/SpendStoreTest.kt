package app.geeg.spend

import app.geeg.TestDataStore
import app.geeg.providers.Provider
import java.time.Duration
import java.time.ZoneId
import java.time.ZonedDateTime
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Rule
import org.junit.Test

class SpendStoreTest {

    @get:Rule
    val storage = TestDataStore()

    private val zone = ZoneId.of("Europe/Amsterdam")
    private val clock = MutableClock(ZonedDateTime.of(2026, 12, 12, 23, 59, 0, 0, zone))
    private val store by lazy { SpendStore(storage.dataStore, clock) }

    @Test
    fun startsAtZero() = runBlocking {
        for (provider in Provider.entries) {
            assertEquals(0L, store.spentToday(provider))
        }
    }

    @Test
    fun addsUpPerProvider() = runBlocking {
        store.add(Provider.CLAUDE, 14_000)
        store.add(Provider.CLAUDE, 6_000)
        store.add(Provider.DEEPSEEK, 3)

        assertEquals(20_000L, store.spentToday(Provider.CLAUDE))
        assertEquals(0L, store.spentToday(Provider.CHATGPT))
        assertEquals(3L, store.spentToday(Provider.DEEPSEEK))
        assertEquals(
            Provider.entries.associateWith { 0L } + mapOf(Provider.CLAUDE to 20_000L, Provider.DEEPSEEK to 3L),
            store.today.first(),
        )
    }

    @Test
    fun spendSurvivesReopeningTheStore() = runBlocking {
        store.add(Provider.CHATGPT, 500)

        assertEquals(500L, SpendStore(storage.dataStore, clock).spentToday(Provider.CHATGPT))
    }

    @Test
    fun aNewLocalDayStartsAtZero() = runBlocking {
        store.add(Provider.CLAUDE, 900_000)

        clock.now = clock.now.plus(Duration.ofMinutes(1))

        assertEquals(0L, store.spentToday(Provider.CLAUDE))
        store.add(Provider.CLAUDE, 5)
        assertEquals(5L, store.spentToday(Provider.CLAUDE))
    }

    @Test
    fun theDayIsTheLocalDateNotTheUtcDate() = runBlocking {
        // 23:59 in Amsterdam is 22:59 UTC: one hour later it is a new day here, still the 12th in UTC.
        store.add(Provider.CLAUDE, 100)

        clock.now = clock.now.plus(Duration.ofHours(1))

        assertEquals(0L, store.spentToday(Provider.CLAUDE))
    }

    @Test
    fun yesterdayIsKeptAndComesBackIfTheClockDoes() = runBlocking {
        store.add(Provider.CLAUDE, 100)
        val yesterday = clock.now
        clock.now = yesterday.plus(Duration.ofDays(1))
        store.add(Provider.CLAUDE, 7)

        clock.now = yesterday

        assertEquals(100L, store.spentToday(Provider.CLAUDE))
    }

    @Test
    fun daysOlderThanThirtyDaysArePruned() = runBlocking {
        val start = clock.now
        store.add(Provider.CLAUDE, 100)
        clock.now = start.plus(Duration.ofDays(30))
        store.add(Provider.CHATGPT, 1)
        clock.now = start
        assertEquals("30 days old is kept", 100L, store.spentToday(Provider.CLAUDE))

        clock.now = start.plus(Duration.ofDays(31))
        store.add(Provider.CHATGPT, 1)

        clock.now = start
        assertEquals("31 days old is gone", 0L, store.spentToday(Provider.CLAUDE))
    }

    @Test
    fun resetClearsOnlyThatProviderToday() = runBlocking {
        store.add(Provider.CLAUDE, 100)
        store.add(Provider.CHATGPT, 200)

        store.resetToday(Provider.CLAUDE)

        assertEquals(0L, store.spentToday(Provider.CLAUDE))
        assertEquals(200L, store.spentToday(Provider.CHATGPT))
    }

    @Test
    fun concurrentAddsAreAllCounted() = runBlocking {
        val perProvider = 200
        val other = SpendStore(storage.dataStore, clock)

        runBlocking(Dispatchers.Default) {
            repeat(perProvider) { i ->
                for (provider in Provider.entries) {
                    launch { (if (i % 2 == 0) store else other).add(provider, 7) }
                }
            }
        }

        for (provider in Provider.entries) {
            assertEquals(perProvider * 7L, store.spentToday(provider))
        }
    }

    @Test
    fun totalStopsAtTheLargestValueInsteadOfOverflowing() = runBlocking {
        store.add(Provider.CLAUDE, Long.MAX_VALUE - 1)
        store.add(Provider.CLAUDE, 5)

        assertEquals(Long.MAX_VALUE, store.spentToday(Provider.CLAUDE))
    }

    @Test
    fun negativeSpendIsRejected() {
        assertThrows(IllegalArgumentException::class.java) {
            runBlocking { store.add(Provider.CLAUDE, -1) }
        }
    }
}
