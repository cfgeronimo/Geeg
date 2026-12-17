package app.geeg.call

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test

class CallAudioTest {

    @Test
    fun quietSpeechIsRaisedAndLoudSpeechIsLeftAlone() {
        val quiet = floatArrayOf(0.05f, -0.1f)
        assertEquals(0.5f, Gain.normalise(quiet).maxOf { kotlin.math.abs(it) }, 1e-6f)
        val loud = floatArrayOf(0.6f, -0.2f)
        assertArrayEquals(loud, Gain.normalise(loud), 0f)
        // Near-silence is not blown up into noise past 8x.
        assertEquals(0.08f, Gain.normalise(floatArrayOf(0.01f)).single(), 1e-6f)
    }

    @Test
    fun preRollKeepsOnlyTheNewestSamples() {
        val buffer = SampleBuffer()
        buffer.addKeepingLast(floatArrayOf(1f, 2f, 3f), keep = 4)
        buffer.addKeepingLast(floatArrayOf(4f, 5f), keep = 4)
        assertArrayEquals(floatArrayOf(2f, 3f, 4f, 5f), buffer.toArray(), 0f)
        val utterance = SampleBuffer()
        utterance.add(buffer)
        utterance.add(floatArrayOf(6f))
        assertArrayEquals(floatArrayOf(2f, 3f, 4f, 5f, 6f), utterance.toArray(), 0f)
    }

    @Test
    fun wordsIgnoreCaseAndPunctuation() {
        assertEquals(listOf("it's", "sunny", "today"), CallWords.of("It's SUNNY, today!"))
    }

    @Test
    fun misheardNameAtTheStartBecomesGeeg() {
        assertEquals("Hey Geeg, play Hey Jude", CallWords.fixName("Hey Jig, play Hey Jude"))
        assertEquals("Hey Geeg play music", CallWords.fixName("Hey Jeeg play music"))
        assertEquals("Geeg, what time is it", CallWords.fixName("P J, what time is it"))
        // Only at the start: a word elsewhere is left alone.
        assertEquals("dance a jig with me", CallWords.fixName("dance a jig with me"))
        assertEquals("geek culture is fun", CallWords.fixName("geek culture is fun"))
    }
}
