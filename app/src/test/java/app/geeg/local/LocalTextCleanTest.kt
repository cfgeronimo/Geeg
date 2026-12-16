package app.geeg.local

import org.junit.Assert.assertEquals
import org.junit.Test

class LocalTextCleanTest {
    @Test
    fun dropsQwenThinking() {
        assertEquals("Hi.", LocalText.clean("<think>\nplan\n</think>\n\nHi."))
    }

    @Test
    fun dropsGemmaThoughtChannel() {
        assertEquals("Hi.", LocalText.clean("<|channel>thought\nplan<channel|>Hi."))
    }

    @Test
    fun aStrayClosingTagMeansEverythingBeforeWasThinking() {
        assertEquals("Got it.", LocalText.clean("I need to plan.\n**Plan:** 1. reply\n</think>\nGot it."))
    }

    @Test
    fun plainAnswersAreUntouched() {
        assertEquals("15% of 80 is 12, plus 12 is 24.", LocalText.clean("  15% of 80 is 12, plus 12 is 24. "))
    }
}
