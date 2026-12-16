package app.geeg.tools

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.time.Clock
import java.time.Instant
import java.time.ZoneOffset

/** Dates, counting and sums are done by code, so the phone model never reasons them out. */
class CodeToolsTest {
    // Wednesday 16 December 2026.
    private val clock = Clock.fixed(Instant.parse("2026-12-16T12:00:00Z"), ZoneOffset.UTC)
    private val rules = ToolRules()
    private fun call(s: String) = rules.matches(s).firstOrNull { it.tool == "time.date_math" || it.tool == "text.count" }

    @Test
    fun dateArithmeticIsExact() = runTest {
        val tool = DateMath(clock)
        assertEquals("That's Saturday, January 30, 2027.", tool.run(mapOf("date" to "today", "amount" to "45", "unit" to "days")).spoken)
        assertEquals("That's Wednesday, December 2, 2026.", tool.run(mapOf("date" to "today", "amount" to "-2", "unit" to "weeks")).spoken)
        assertEquals("That's Friday, December 25, 2026.", tool.run(mapOf("date" to "christmas")).spoken)
        assertEquals(false, tool.run(mapOf("date" to "the meeting")).ok)
    }

    @Test
    fun countingIsExact() = runTest {
        assertEquals("\"strawberry\" has 3 Rs.", TextCount.run(mapOf("text" to "strawberry", "what" to "r")).spoken)
        assertEquals("10 letters.", TextCount.run(mapOf("text" to "strawberry", "what" to "letters")).spoken)
        assertEquals("4 words.", TextCount.run(mapOf("text" to "the quick brown fox", "what" to "words")).spoken)
    }

    @Test
    fun everydayPhrasesReachTheCodeTools() {
        assertEquals(mapOf("date" to "now", "amount" to "45", "unit" to "days"), call("what day is 45 days from now")?.args)
        assertEquals(mapOf("date" to "today", "amount" to "-10", "unit" to "days"), call("what day was 10 days ago")?.args)
        assertEquals(mapOf("date" to "christmas", "amount" to "-2", "unit" to "weeks"), call("what's the date 2 weeks before christmas?")?.args)
        assertEquals(mapOf("date" to "march 3"), call("what day of the week is march 3")?.args)
        assertEquals(mapOf("text" to "strawberry", "what" to "r"), call("how many r's are in strawberry?")?.args)
        // Live miss on the N30: this wording fell through to the model, which said "10 letters".
        assertEquals(mapOf("text" to "strawberry", "what" to "r"), call("how many letter r are in the word strawberry")?.args)
        assertEquals(mapOf("text" to "strawberry", "what" to "r"), call("how many letters r are there in strawberry?")?.args)
        assertEquals(mapOf("text" to "banana", "what" to "a"), call("how many a letters are in banana")?.args)
        assertEquals(mapOf("text" to "mississippi", "what" to "letters"), call("how many letters are in the word mississippi")?.args)
        // Not dates or counts: left for the other rules or the model.
        assertNull(call("what day is it"))
        assertNull(call("what day is the meeting"))
        assertNull(call("how many days until christmas"))
    }

    @Test
    fun wrongSumsInAnAnswerAreCorrectedAndRightOnesLeftAlone() {
        assertEquals("So 12 x 7 = 84 in total." to 1, SelfCheck.fix("So 12 x 7 = 74 in total."))
        assertEquals("15% of 80 is 12, so tip that." to 1, SelfCheck.fix("15% of 80 is 14, so tip that."))
        assertEquals("1,200 / 3 = 400" to 1, SelfCheck.fix("1,200 / 3 = 300"))
        for (fine in listOf("12 x 7 = 84.", "10 / 3 = 3.33", "10 / 3 = 3.3", "10 / 3 is 3", "The game is on 12-16 = fun", "No numbers here.", "20 percent of 50 is 10")) {
            assertEquals(fine, fine to 0, SelfCheck.fix(fine))
        }
    }
}
