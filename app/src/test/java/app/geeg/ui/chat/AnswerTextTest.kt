package app.geeg.ui.chat

import org.junit.Assert.assertEquals
import org.junit.Test

class AnswerTextTest {
    @Test
    fun `a link on its own line shows only as a chip`() {
        val (shown, links) = answerText(
            "We were working on Garage shelves. Still open: buy brackets.\n[Open Garage shelves](geeg://project/1)"
        )
        assertEquals("We were working on Garage shelves. Still open: buy brackets.", shown)
        assertEquals(listOf("Open Garage shelves" to "geeg://project/1"), links)
    }

    @Test
    fun `a link inside a sentence keeps its label in the text`() {
        val (shown, links) = answerText("Garage shelves has 1 file: [plan.txt](geeg://file/1/plan.txt).")
        assertEquals("Garage shelves has 1 file: plan.txt.", shown)
        assertEquals(listOf("plan.txt" to "geeg://file/1/plan.txt"), links)
    }

    @Test
    fun `text without links is unchanged`() {
        assertEquals("Hello.\n\nSecond line." to emptyList<Pair<String, String>>(), answerText("Hello.\n\nSecond line."))
    }
}
