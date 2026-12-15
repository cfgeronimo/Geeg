package app.geeg.wakeword

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class WakeWordTest {
    @get:Rule val tmp = TemporaryFolder()

    @Test fun oneHeyGeegOpensOneCall() {
        val d = WakeDebounce(gapMs = 3_000)
        assertTrue(d.accept(10_000))
        assertFalse(d.accept(11_000))
        assertFalse(d.accept(12_999))
        assertTrue(d.accept(13_000))
    }

    @Test fun filesAreReadyOnlyWhenAllFourAreThere() {
        val files = WakeWordFiles(tmp.root)
        assertFalse(files.ready)
        listOf(files.encoder, files.decoder, files.joiner).forEach { it.writeText("x") }
        assertFalse(files.ready)
        files.tokens.writeText("x")
        assertTrue(files.ready)
    }

    @Test fun everyPhraseIsReportedAsHeyGeeg() {
        val phrases = WakeWord.KEYWORDS.split('/')
        assertEquals(3, phrases.size)
        phrases.forEach { assertTrue(it, it.trim().endsWith("@HEY_GEEG")) }
        // Word pieces only: each phrase starts with a word-start piece.
        phrases.forEach { assertTrue(it, it.startsWith("▁")) }
    }
}
