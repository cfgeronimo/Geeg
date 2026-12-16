package app.geeg.call

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SentenceChunkerTest {

    @Test
    fun speaksEachSentenceAsSoonAsItEnds() {
        val chunker = SentenceChunker()
        assertEquals(emptyList<String>(), chunker.add("The capital of Fra"))
        assertEquals(listOf("The capital of France is Paris."), chunker.add("nce is Paris. It is"))
        assertEquals(emptyList<String>(), chunker.add(" lovely."))
        assertEquals("It is lovely.", chunker.finish())
    }

    @Test
    fun aDecimalPointIsNotTheEndOfASentence() {
        val chunker = SentenceChunker()
        assertEquals(emptyList<String>(), chunker.add("It costs 3.50 today"))
        assertEquals("It costs 3.50 today", chunker.finish())
    }

    @Test
    fun longClausesBreakAtACommaShortOnesDoNot() {
        val chunker = SentenceChunker(minWordsBeforeComma = 4)
        assertEquals(emptyList<String>(), chunker.add("Yes, "))
        assertEquals(listOf("Yes, I can do that for you,"), chunker.add("I can do that for you, then "))
    }

    @Test
    fun markdownAndListMarksAreNotReadAloud() {
        val chunker = SentenceChunker()
        assertEquals(listOf("Buy milk"), chunker.add("- **Buy milk**\n"))
        assertNull(chunker.add("```\n").firstOrNull())
    }

    @Test
    fun theFirstPieceCanBeCutSooner() {
        val chunker = SentenceChunker(minWordsBeforeComma = 8, firstMinWords = 4)
        assertEquals(listOf("Oh nice, that sounds great,"), chunker.add("Oh nice, that sounds great, and "))
        assertEquals(emptyList<String>(), chunker.add("then we can go, "))
    }

    @Test
    fun aShortFormIsNotTheEndOfASentence() {
        val chunker = SentenceChunker()
        assertEquals(listOf("Dr. Lee said yes."), chunker.add("Dr. Lee said yes. Bring"))
        assertEquals(listOf("Bring fruit, e.g. apples."), chunker.add(" fruit, e.g. apples. And J. Smith"))
        // "no." is a whole sentence, not a short form.
        assertEquals(listOf("And J. Smith is in.", "I said no."), chunker.add(" is in. I said no. Okay"))
    }
}
