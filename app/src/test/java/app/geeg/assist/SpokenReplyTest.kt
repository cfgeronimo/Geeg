package app.geeg.assist

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SpokenReplyTest {
    @Test fun speaksTwoPlainSentencesAndKeepsSourcesForTheScreen() {
        val answer = "**Paris** is the capital [1]. It has 2 million people. See [Wiki](https://en.wikipedia.org/wiki/Paris) for more. Also https://example.com/a."
        val r = SpokenReply.shape(answer)
        assertEquals("Paris is the capital. It has 2 million people.", r.spoken)
        assertEquals(listOf("https://en.wikipedia.org/wiki/Paris", "https://example.com/a"), r.sources)
        assertEquals(answer, r.screen)
        assertTrue(r.trimmed)
    }

    @Test fun dropsCodeAndListMarks() {
        val r = SpokenReply.shape("# Steps\n- Open it.\n```kotlin\nval x = 1\n```", maxSentences = 3)
        assertEquals("Steps Open it.", r.spoken)
    }

    @Test fun aShortAnswerIsNotTrimmed() {
        assertFalse(SpokenReply.shape("Yes.").trimmed)
    }

    @Test fun aLongSentenceIsCutAtAWord() {
        val r = SpokenReply.shape("word ".repeat(100).trim() + ".", maxChars = 20)
        assertTrue(r.spoken.endsWith("…"))
        assertTrue(r.spoken.length <= 21)
    }
}
