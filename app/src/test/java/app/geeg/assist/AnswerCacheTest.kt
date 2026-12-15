package app.geeg.assist

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class AnswerCacheTest {
    private var time = 0L
    private val cache = AnswerCache(capacity = 2, now = { time })

    @Test fun sameQuestionAnyWordingHits() {
        cache.put("What's the weather?", "Sunny", listOf("https://x"), SearchGate.Freshness.HOURLY)
        assertEquals("Sunny", cache.get("hey geeg whats the weather")?.answer)
    }

    @Test fun entriesExpire() {
        cache.put("weather", "Sunny", emptyList(), SearchGate.Freshness.LIVE)
        time += SearchGate.Freshness.LIVE.ttlMillis
        assertNull(cache.get("weather"))
    }

    @Test fun leastRecentlyUsedIsDropped() {
        cache.put("a", "1", emptyList(), SearchGate.Freshness.STABLE)
        cache.put("b", "2", emptyList(), SearchGate.Freshness.STABLE)
        cache.get("a")
        cache.put("c", "3", emptyList(), SearchGate.Freshness.STABLE)
        assertNull(cache.get("b"))
        assertEquals("1", cache.get("a")?.answer)
        assertEquals(2, cache.size)
    }
}
