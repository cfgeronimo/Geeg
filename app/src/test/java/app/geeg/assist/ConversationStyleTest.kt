package app.geeg.assist

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ConversationStyleTest {
    @Test fun replyLengthFollowsTheirs() {
        val s = ConversationStyle()
        assertEquals(1, s.sentencesFor("time?"))
        assertEquals(2, s.sentencesFor("can you tell me a bit about how solar panels actually work"))
        assertEquals(3, s.sentencesFor("word ".repeat(40)))
    }

    @Test fun usesANameNowAndThenAndRotates() {
        val s = ConversationStyle(names = listOf("cfg", "los"), nameEvery = 2)
        assertEquals("cfg", s.nameForNextReply())
        assertNull(s.nameForNextReply())
        assertEquals("los", s.nameForNextReply())
        assertNull(s.nameForNextReply())
        assertEquals("cfg", s.nameForNextReply())
    }

    @Test fun atMostOneClarifyingQuestionInARow() {
        val s = ConversationStyle()
        assertTrue(s.mayClarify())
        s.recordTurn(askedToClarify = true)
        assertFalse(s.mayClarify())
        s.recordTurn(askedToClarify = false)
        assertTrue(s.mayClarify())
    }

    @Test fun promptLineNamesThemAndTheOneQuestionRule() {
        val line = ConversationStyle().systemPromptLine()
        assertTrue(line.contains("cfg, los, boss"))
        assertTrue(line.contains("one short question at most"))
    }
}
