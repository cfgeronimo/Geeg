package app.geeg.assist

import app.geeg.assist.SearchGate.Decision.MODEL
import app.geeg.assist.SearchGate.Decision.WEB
import app.geeg.assist.SearchGate.Freshness
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SearchGateTest {
    @Test fun stableFactsStayWithTheModel() {
        for (q in listOf("what is the capital of France", "how do I boil an egg", "who wrote Hamlet", "explain photosynthesis")) {
            assertEquals(q, MODEL, SearchGate.decide(q).decision)
        }
    }

    @Test fun changingThingsGoToTheWeb() {
        assertEquals(Freshness.HOURLY, SearchGate.decide("what's the weather in Austin").freshness)
        assertEquals(Freshness.LIVE, SearchGate.decide("what's the Lakers score right now").freshness)
        assertEquals(WEB, SearchGate.decide("bitcoin price").decision)
        assertEquals(WEB, SearchGate.decide("who won the game last night").decision)
    }

    @Test fun anExplicitAskSearches() {
        assertEquals(WEB, SearchGate.decide("look it up: tallest building").decision)
        assertEquals(WEB, SearchGate.decide("search for cheap flights").decision)
    }

    @Test fun aRecentYearSearchesAndAnOldOneDoesNot() {
        assertEquals(WEB, SearchGate.decide("best phones of 2026").decision)
        assertEquals(MODEL, SearchGate.decide("what happened in 1969").decision)
    }

    @Test fun anUnsureModelAnswerAsksForOneSearch() {
        assertTrue(SearchGate.needsSearchAfter("I'm not sure, but I think so."))
        assertTrue(SearchGate.needsSearchAfter("As of my last training update, it was 5."))
        assertFalse(SearchGate.needsSearchAfter("Paris is the capital of France."))
    }
}
