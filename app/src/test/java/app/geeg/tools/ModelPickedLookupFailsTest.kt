package app.geeg.tools

import app.geeg.router.AnswerPath
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test
import java.time.Clock
import java.time.Instant
import java.time.ZoneOffset

class ModelPickedLookupFailsTest {
    private val clock = Clock.fixed(Instant.parse("2026-12-16T12:00:00Z"), ZoneOffset.UTC)

    @Test
    fun aMemoryQuestionTheModelSentToTheDateToolGoesBackToTheChat() = runTest {
        val runner = ToolRunner(ToolRegistry(listOf(DateMath(clock))), ToolRules()) { _, _ ->
            """{"tool":"time.date_math","args":{"date":"test bin day"}}"""
        }
        assertEquals(ToolRunner.Outcome.NotATool, runner.handle("when is the test bin day?"))
    }

    @Test
    fun aFailedToolIsNotFirstTry() {
        AnswerPath.take()
        AnswerPath.toolFailed()
        AnswerPath.record(retried = false, handedOff = false, selfFixed = false)
        AnswerPath.record(retried = false, handedOff = false, selfFixed = false)
        val turns = AnswerPath.take()
        assertFalse(turns[0].firstTry)
        assertEquals(true, turns[1].firstTry)
    }
}
