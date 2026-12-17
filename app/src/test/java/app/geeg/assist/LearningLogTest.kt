package app.geeg.assist

import app.geeg.assist.LearningLog.Outcome.CORRECTED
import app.geeg.assist.LearningLog.Outcome.FAILED
import app.geeg.assist.LearningLog.Outcome.WORKED
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LearningLogTest {
    @Test fun threeWinsInARowMakeAShortcut() {
        val log = LearningLog()
        repeat(2) { log.record("put on Alien", "CMD movie.play Alien", WORKED) }
        assertNull(log.shortcutFor("put on Alien"))
        log.record("Hey Geeg, put on Alien!", "CMD movie.play Alien", WORKED)
        assertEquals("CMD movie.play Alien", log.shortcutFor("put on alien"))
        assertTrue(log.shortcutRunsWithoutAsking("put on Alien"))
    }

    @Test fun aFailureOrCorrectionResetsIt() {
        val log = LearningLog()
        repeat(3) { log.record("play jazz", "CMD spotify.play jazz", WORKED) }
        log.record("play jazz", "CMD spotify.play jazz", FAILED)
        assertNull(log.shortcutFor("play jazz"))
    }

    @Test fun aRiskyShortcutStillAsks() {
        val log = LearningLog()
        repeat(3) { log.record("call mom", "CMD phone.call Mom", WORKED) }
        assertEquals("CMD phone.call Mom", log.shortcutFor("call mom"))
        assertFalse(log.shortcutRunsWithoutAsking("call mom"))
    }

    @Test fun correctionsBecomeLessonsNewestFirst() {
        val log = LearningLog()
        log.record("put on Alien", "CMD movie.play Alien", CORRECTED, "Alien means the 1979 film")
        log.record("weather", "", CORRECTED, "use Fahrenheit")
        assertEquals(listOf("use Fahrenheit", "Alien means the 1979 film"), log.lessons())
        assertTrue(log.summary().contains("Lesson: use Fahrenheit"))
    }

    @Test fun survivesARestartAndCanBeWiped() {
        val storage = LearningLog.Storage.InMemory()
        val log = LearningLog(storage)
        repeat(3) { log.record("pause", "CMD movie.pause", WORKED) }
        log.record("x", "y", CORRECTED, "tab\there\nand a \\ slash")
        val again = LearningLog(storage)
        assertEquals("CMD movie.pause", again.shortcutFor("pause"))
        assertEquals("tab\there\nand a \\ slash", again.lessons().single())
        again.forget("pause")
        assertNull(again.shortcutFor("pause"))
        again.wipe()
        assertTrue(LearningLog(storage).all.isEmpty())
    }
}
