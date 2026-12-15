package app.geeg.assist

import org.junit.Assert.assertEquals
import org.junit.Test

class QueryRewriterTest {
    @Test fun dropsWakeWordAndFiller() {
        assertEquals("weather in Austin", QueryRewriter.clean("Hey Geeg, can you tell me weather in Austin please?"))
        assertEquals("tallest building", QueryRewriter.clean("look up tallest building"))
    }

    @Test fun shortFollowUpBorrowsTheLastTopic() {
        assertEquals("weather Austin tomorrow", QueryRewriter.rewrite("what about tomorrow?", "what's the weather in Austin"))
        assertEquals("Barack Obama how old is", QueryRewriter.rewrite("how old is he", "who is Barack Obama"))
    }

    @Test fun aNewQuestionIsLeftAlone() {
        assertEquals("price of gold", QueryRewriter.rewrite("price of gold", "what's the weather in Austin"))
        assertEquals("price of gold", QueryRewriter.rewrite("price of gold", null))
    }
}
