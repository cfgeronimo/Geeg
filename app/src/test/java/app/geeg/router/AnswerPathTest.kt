package app.geeg.router

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AnswerPathTest {
    @Test
    fun retriesAndHandOffsAreNotFirstTry_selfFixIs() {
        AnswerPath.take()
        AnswerPath.record(retried = false, handedOff = false, selfFixed = true)
        AnswerPath.record(retried = true, handedOff = false, selfFixed = false)
        AnswerPath.record(retried = false, handedOff = true, selfFixed = false)
        val turns = AnswerPath.take()
        assertEquals(listOf(true, false, false), turns.map { it.firstTry })
        assertTrue(AnswerPath.take().isEmpty())
        assertFalse(turns.all { it.firstTry })
    }
}
