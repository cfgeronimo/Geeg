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

class LocalPromptTest {
    @org.junit.Test
    fun aQuestionAboutASongIsAnsweredNotPlayed() {
        // Commands eval on the N30, Dec 16: "who sang Hey Jude?" came back as a play command twice.
        org.junit.Assert.assertTrue("\"who sang Hey Jude?\" -> The Beatles." in LOCAL_SYSTEM_PROMPT)
        // The command list still comes first, so the cached prompt start stays the same within a version.
        org.junit.Assert.assertTrue(LOCAL_SYSTEM_PROMPT.indexOf("CMD spotify.play") < LOCAL_SYSTEM_PROMPT.indexOf("who sang"))
    }
}
