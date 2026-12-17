package app.geeg.assist

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RiskyActionTest {
    @Test fun callsTextsMailDeletesMoneyAndInstallsAsk() {
        for (r in listOf("call mom", "text Sam I'm late", "send the email", "delete my photos", "pay the bill", "install that app")) {
            assertTrue(r, RiskyAction.needsConfirm(r))
        }
    }

    @Test fun safeThingsGoStraightThrough() {
        for (r in listOf("play Hey Jude", "pause the movie", "what's the weather", "turn up the volume")) {
            assertFalse(r, RiskyAction.needsConfirm(r))
        }
    }

    @Test fun onlyAClearYesIsAYes() {
        assertTrue(RiskyAction.isYes("yes"))
        assertTrue(RiskyAction.isYes("Yeah, go ahead"))
        assertFalse(RiskyAction.isYes("yes, no wait"))
        assertFalse(RiskyAction.isYes("what?"))
        assertFalse(RiskyAction.isYes(""))
        assertTrue(RiskyAction.isNo("cancel"))
    }

    @Test fun thePromptRepeatsTheRequest() {
        assertEquals("Just to check: call mom. Yes or no?", RiskyAction.confirmPrompt("Hey Geeg, call mom"))
    }
}
