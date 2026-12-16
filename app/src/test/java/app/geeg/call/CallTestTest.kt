package app.geeg.call

import app.geeg.providers.ChatMessage
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class CallTestTest {
    @get:Rule val tmp = TemporaryFolder()

    private fun setUp(cases: String = """[{"id":"q1","level":1,"wav":"q1.wav","expect":["Beatles"],"wait_s":5}]"""): File {
        val files = tmp.newFolder("files")
        val dir = CallTest.dir(files).apply { mkdirs() }
        wav(File(dir, "q1.wav"), ShortArray(1600) { 1000 })
        File(dir, "run.json").writeText("""{"batch":"b1","cases":$cases}""")
        return files
    }

    @Test fun normalCallsHaveNoTestRun() {
        assertNull(CallTest.take(tmp.newFolder("files")))
    }

    @Test fun aRunIsTakenOnceSoTheNextCallIsNormal() {
        val files = setUp()
        val run = CallTest.take(files)
        assertNotNull(run)
        assertEquals("b1", run!!.batch)
        assertEquals(listOf("Beatles"), run.cases.single().expect)
        assertEquals(5_000L, run.cases.single().waitMillis)
        assertNull(CallTest.take(files))
    }

    @Test fun anOldRunFileNeverFires() {
        val files = setUp()
        val now = File(CallTest.dir(files), "run.json").lastModified() + CallTest.FRESH_MILLIS + 1
        assertNull(CallTest.take(files, now))
        assertNull(CallTest.take(files))
    }

    @Test fun recordingsOutsideTheTestFolderAreRefused() {
        val files = setUp("""[{"id":"x","wav":"../secret.wav"}]""")
        File(files, "secret.wav").writeBytes(ByteArray(10))
        assertNull(CallTest.take(files))
    }

    @Test fun passingNeedsEveryExpectedWord() {
        assertTrue(CallTest.passes(listOf("beatles"), "That was The Beatles, in 1968."))
        assertTrue(CallTest.passes(listOf("3 pm", "Tuesday"), "Tuesday at 3 PM."))
        assertFalse(CallTest.passes(listOf("beatles"), "Playing Hey Jude on Spotify."))
    }

    @Test fun theQueuePlaysEachQuestionAfterTheLastAnswerAndThenEnds() {
        val files = setUp()
        val run = CallTest.take(files)!!
        var t = 0L
        var idle = true
        val ended = ArrayList<String>()
        var done = false
        val mic = QueueMic(run.cases, { idle }, { ended += it.id }, { done = true }, firstDelayMillis = 100, settleMillis = 50, clock = { t }, realTime = false)
        mic.start()
        val pcm = ShortArray(400)
        // Silence until the first delay has passed and the call is quiet.
        assertEquals(400, mic.read(pcm)); assertEquals(0, pcm[0].toInt())
        t = 200
        mic.read(pcm) // idle starts counting
        t = 260
        mic.read(pcm) // ready: the clip is loaded, silence this read
        var heardAudio = false
        repeat(5) { mic.read(pcm); if (pcm[0].toInt() == 1000) heardAudio = true }
        assertTrue(heardAudio)
        assertEquals(listOf("q1"), ended)
        // Geeg answers: not idle, so no end yet.
        idle = false; t = 300; mic.read(pcm); assertFalse(done)
        idle = true; t = 400; mic.read(pcm); t = 500
        assertEquals(-1, mic.read(pcm))
        assertTrue(done)
    }

    @Test fun theRecorderWritesHeardAnswerAndTimes() {
        val files = setUp()
        val run = CallTest.take(files)!!
        var t = 1_000L
        val rec = CallTestRecorder(run) { t }
        rec.clipEnded(run.cases.single(), lines = 1)
        t = 1_300; rec.onState(CallState(phase = CallPhase.THINKING))
        t = 1_400; rec.onState(CallState(phase = CallPhase.SPEAKING, said = "Mm, one sec."))
        t = 2_100; rec.onState(CallState(phase = CallPhase.SPEAKING, said = "Mm, one sec. The Beatles."))
        val lines = listOf(
            ChatMessage(ChatMessage.Role.ASSISTANT, "Hey los."),
            ChatMessage(ChatMessage.Role.USER, "who sang hey jude"),
            ChatMessage(ChatMessage.Role.ASSISTANT, "The Beatles."),
        )
        t = 4_000; rec.onState(CallState(phase = CallPhase.LISTENING, lines = lines))
        rec.close()
        val out = run.results.readLines()
        assertEquals(1, out.size)
        val line = JSONObject(out.single())
        assertEquals("q1", line.getString("id"))
        assertEquals("who sang hey jude", line.getString("heard"))
        assertEquals("The Beatles.", line.getString("answer"))
        assertEquals(400, line.getLong("first_sound_ms"))
        assertEquals(1_100, line.getLong("first_answer_said_ms"))
        assertEquals(3_000, line.getLong("total_ms"))
        assertTrue(line.getBoolean("pass"))
    }

    @Test fun aQuestionWithNoAnswerIsWrittenAsTimedOut() {
        val files = setUp()
        val run = CallTest.take(files)!!
        val rec = CallTestRecorder(run) { 0L }
        rec.clipEnded(run.cases.single(), lines = 0)
        rec.close()
        val line = JSONObject(run.results.readLines().single())
        assertTrue(line.getBoolean("timed_out"))
        assertFalse(line.getBoolean("pass"))
    }

    private fun wav(file: File, samples: ShortArray): File {
        val rate = PhoneMic.SAMPLE_RATE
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

class PhoneTokensTest {
    @org.junit.Test
    fun totalsAddUpEveryAnswer() {
        val before = app.geeg.llama.PhoneTokens.totals()
        app.geeg.llama.PhoneTokens.record(app.geeg.llama.PhoneTokens.Count(prompt = 1500, reused = 1200, written = 40))
        app.geeg.llama.PhoneTokens.record(app.geeg.llama.PhoneTokens.Count(prompt = 300, reused = 0, written = 10))
        val after = app.geeg.llama.PhoneTokens.totals()
        org.junit.Assert.assertArrayEquals(longArrayOf(1800, 1200, 50, 2), LongArray(4) { after[it] - before[it] })
        org.junit.Assert.assertEquals(300, app.geeg.llama.PhoneTokens.last.read)
    }
}
