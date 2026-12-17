package app.geeg.call

import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class HearingTestTest {
    @get:Rule val tmp = TemporaryFolder()

    @Test fun perfectMatchIgnoringCaseAndPunctuation() {
        assertEquals(0.0, HearingTest.wordErrorRate("Turn on the Wi-Fi, please.", "turn on the wi fi please"), 1e-9)
    }

    @Test fun oneWrongWordOutOfFour() {
        assertEquals(0.25, HearingTest.wordErrorRate("play some jazz music", "play some jasmine music"), 1e-9)
    }

    @Test fun droppedAndAddedWordsCount() {
        assertEquals(0.5, HearingTest.wordErrorRate("what time is it", "what time"), 1e-9)
        assertEquals(0.5, HearingTest.wordErrorRate("hello there", "hello there friend"), 1e-9)
    }

    @Test fun nothingHeardIsAllWrong() {
        assertEquals(1.0, HearingTest.wordErrorRate("set a timer", ""), 1e-9)
    }

    @Test fun readsWavAndRejectsWrongRate() {
        val good = wav(tmp.newFile("a.wav"), rate = 16_000, samples = shortArrayOf(1, -2, 3))
        assertEquals(listOf<Short>(1, -2, 3), WavMic.readWav(good).toList())
        val bad = wav(tmp.newFile("b.wav"), rate = 44_100, samples = shortArrayOf(1))
        val error = runCatching { WavMic.readWav(bad) }.exceptionOrNull()
        assertTrue(error?.message.orEmpty().contains("16 kHz"))
    }

    @Test fun wavMicEndsAfterTailOfSilence() {
        val file = wav(tmp.newFile("c.wav"), rate = 16_000, samples = ShortArray(1_000) { 5 })
        val mic = WavMic(file, tailMs = 100, realTime = false)
        mic.start()
        val buf = ShortArray(512)
        var total = 0
        while (true) {
            val n = mic.read(buf)
            if (n < 0) break
            total += n
        }
        assertEquals(1_000 + 1_600, total)
        assertTrue(mic.audioEndedAt > 0)
    }

    @Test fun runMeasuresEachEngineAndReports() = runTest {
        val bench = tmp.newFolder("bench")
        wav(File(bench, "one.wav"), rate = 16_000, samples = ShortArray(160))
        File(bench, "one.txt").writeText("open spotify")
        val test = HearingTest(bench) {}
        val runs = test.run("fake") { mic -> FakeEars(mic, "open spotify") } +
            test.run("deaf") { mic -> FakeEars(mic, null) }
        assertEquals(0.0, runs[0].wer, 1e-9)
        assertTrue(runs[0].endDelayMs != null)
        assertEquals(1.0, runs[1].wer, 1e-9)
        assertNull(runs[1].endDelayMs)
        val report = test.report(runs)
        assertTrue(File(bench, "results.txt").readText() == report)
        assertTrue(report.contains("deaf: words wrong 100.0%"))
        assertTrue(report.contains("missed 1/1"))
    }

    /** Reads the whole file, then says [text] (or nothing). */
    private class FakeEars(private val mic: WavMic, private val text: String?) : Ears {
        override fun hear(): Flow<Heard> = flow {
            mic.start()
            val buf = ShortArray(512)
            while (mic.read(buf) >= 0) Unit
            if (text != null) {
                emit(Heard.Partial(text))
                emit(Heard.Final(text))
            }
        }
    }

    private fun wav(file: File, rate: Int, samples: ShortArray): File {
        val data = samples.size * 2
        val b = ByteBuffer.allocate(44 + data).order(ByteOrder.LITTLE_ENDIAN)
        b.put("RIFF".toByteArray()).putInt(36 + data).put("WAVE".toByteArray())
        b.put("fmt ".toByteArray()).putInt(16).putShort(1).putShort(1).putInt(rate).putInt(rate * 2).putShort(2).putShort(16)
        b.put("data".toByteArray()).putInt(data)
        samples.forEach { b.putShort(it) }
        file.writeBytes(b.array())
        return file
    }
}
