package app.geeg.call

import java.io.File
import org.json.JSONArray
import org.json.JSONObject

/**
 * The recorded-question path for call checks (cfg, Dec 16: "Recorded questions path but use
 * increasingly more complex questions and record development purposes"). Instead of a laptop
 * speaker talking at the phone across the room, a call can be fed recorded questions straight
 * into its hearing, one after another, and every answer is written down with its timing.
 *
 * Test-only, and never active in normal use:
 * - it runs only when `files/calltest/run.json` exists. That folder is the app's private storage,
 *   so only the app itself or root (the laptop, over adb with su) can put the file there;
 * - the file must be under [FRESH_MILLIS] old, so a forgotten one never fires later;
 * - it is taken at the start of one call (renamed to run.used.json), so the next call is normal.
 *
 * run.json: {"batch": "b1", "cases": [{"id", "level", "wav", "expect": [words], "wait_s"}]}.
 * "wav" is a file in the same folder, 16 kHz mono 16-bit. The questions are made up; nothing about
 * cfg goes in them. Results are appended to `files/calltest/results.jsonl`, one line per case.
 */
object CallTest {
    const val FRESH_MILLIS = 15 * 60_000L
    const val DEFAULT_WAIT_MILLIS = 45_000L

    data class Case(val id: String, val level: Int, val wav: File, val expect: List<String>, val waitMillis: Long)

    class Run(val batch: String, val cases: List<Case>, val results: File)

    fun dir(filesDir: File) = File(filesDir, "calltest")

    /** The run waiting for this call, taken so it runs only once; null in normal use. */
    fun take(filesDir: File, now: Long = System.currentTimeMillis()): Run? {
        val dir = dir(filesDir)
        val file = File(dir, "run.json")
        if (!file.isFile) return null
        val used = File(dir, "run.used.json")
        used.delete()
        val fresh = now - file.lastModified() in 0..FRESH_MILLIS
        file.renameTo(used)
        if (!fresh) {
            CallLog.info("call test: run.json is older than ${FRESH_MILLIS / 60_000} minutes, ignored")
            return null
        }
        return runCatching { parse(used.readText(), dir) }
            .onFailure { CallLog.problem("call test: run.json could not be read", it) }
            .getOrNull()
            ?.takeIf { it.cases.isNotEmpty() }
    }

    fun parse(json: String, dir: File): Run {
        val root = JSONObject(json)
        val list = root.getJSONArray("cases")
        val cases = (0 until list.length()).map { i ->
            val c = list.getJSONObject(i)
            val wav = File(dir, c.getString("wav"))
            require(wav.canonicalPath.startsWith(dir.canonicalPath + File.separator)) { "case ${c.optString("id")}: wav must be in ${dir.name}" }
            require(wav.isFile) { "case ${c.optString("id")}: ${wav.name} is missing" }
            val expect = c.optJSONArray("expect")?.let { a -> (0 until a.length()).map { a.getString(it) } }.orEmpty()
            Case(
                id = c.optString("id", "case${i + 1}"),
                level = c.optInt("level", 1),
                wav = wav,
                expect = expect,
                waitMillis = if (c.has("wait_s")) c.getLong("wait_s") * 1000 else DEFAULT_WAIT_MILLIS,
            )
        }
        return Run(root.optString("batch", ""), cases, File(dir, "results.jsonl"))
    }

    /** A case passes when every expected word or phrase is in the answer (case and punctuation ignored). */
    fun passes(expect: List<String>, answer: String): Boolean {
        val said = norm(answer)
        return expect.all { norm(it) in said }
    }

    private fun norm(text: String) = " " + text.lowercase().replace(Regex("[^a-z0-9%]+"), " ").trim() + " "

    fun resultLine(
        run: Run, case: Case, heard: String, answer: String, firstSoundMillis: Long?, totalMillis: Long?, at: Long,
        timedOut: Boolean, firstAnswerMillis: Long? = null, tokens: LongArray? = null,
    ): String = JSONObject()
        .put("batch", run.batch)
        .put("id", case.id)
        .put("level", case.level)
        .put("heard", heard)
        .put("answer", answer.take(2000))
        .put("expect", JSONArray(case.expect))
        .put("pass", !timedOut && passes(case.expect, answer))
        .put("first_sound_ms", firstSoundMillis ?: JSONObject.NULL)
        .put("first_answer_said_ms", firstAnswerMillis ?: JSONObject.NULL)
        .put("total_ms", totalMillis ?: JSONObject.NULL)
        .put("timed_out", timedOut)
        .put("tokens", tokens?.let { JSONObject().put("prompt", it[0]).put("reused", it[1]).put("written", it[2]).put("answers", it[3]) } ?: JSONObject.NULL)
        .put("at", at)
        .toString()
}

/**
 * Feeds a run's recorded questions into the call as if they came from the microphone, at real-time
 * pace with silence between them. The next question starts only once Geeg has finished answering
 * ([idle] true for [settleMillis]) or the case's wait ran out. [onClipEnd] gets each case when its
 * audio has been fed; [onDone] runs after the last answer.
 */
class QueueMic(
    private val cases: List<CallTest.Case>,
    private val idle: () -> Boolean,
    private val onClipEnd: (CallTest.Case) -> Unit,
    private val onDone: () -> Unit,
    private val firstDelayMillis: Long = 3_000,
    private val settleMillis: Long = 1_500,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    private val realTime: Boolean = true,
) : Mic {
    private var index = -1
    private var clip = ShortArray(0)
    private var pos = 0
    private var waitingSince = 0L
    private var idleSince: Long? = null
    private var startedAt = 0L
    private var fed = 0L
    private var done = false

    override fun start() {
        startedAt = clock()
        waitingSince = startedAt
        idleSince = null
    }

    override fun read(pcm: ShortArray): Int {
        if (done) return -1
        if (index >= 0 && pos < clip.size) {
            val n = minOf(pcm.size, clip.size - pos)
            System.arraycopy(clip, pos, pcm, 0, n)
            pos += n
            if (pos >= clip.size) {
                onClipEnd(cases[index])
                waitingSince = clock()
                idleSince = null
            }
            return pace(n)
        }
        // Between questions: silence, until Geeg is done answering or the wait runs out.
        val t = clock()
        if (idle()) { if (idleSince == null) idleSince = t } else idleSince = null
        val settled = idleSince?.let { t - it >= settleMillis } ?: false
        val ready = if (index < 0) t - startedAt >= firstDelayMillis && settled
        else (settled && t - waitingSince >= settleMillis) || t - waitingSince >= cases[index].waitMillis
        if (ready) {
            if (index + 1 >= cases.size) {
                done = true
                onDone()
                return -1
            }
            index++
            clip = WavMic.readWav(cases[index].wav)
            pos = 0
        }
        pcm.fill(0)
        return pace(pcm.size)
    }

    private fun pace(n: Int): Int {
        fed += n
        if (realTime) {
            val due = startedAt + fed * 1000 / PhoneMic.SAMPLE_RATE
            val wait = due - clock()
            if (wait > 0) Thread.sleep(wait)
        }
        return n
    }

    override fun release() = Unit
}

/**
 * Writes down each recorded question's answer as the call goes: what Geeg heard, what it said, how
 * long until the first sound (a filler like "Mm, one sec." counts), until the first piece of the real
 * answer had been spoken (first_answer_said_ms: the call screen updates "said" after each piece, so
 * this is the end of the first answer sentence, not its start), and until the answer was finished.
 */
class CallTestRecorder(private val run: CallTest.Run, private val now: () -> Long = { System.nanoTime() / 1_000_000 }) {
    private var current: CallTest.Case? = null
    private var clipEnd = 0L
    private var firstSound: Long? = null
    private var firstAnswer: Long? = null
    private var tokensAtStart: LongArray? = null
    private var linesAtStart = 0
    private var sawThinking = false
    private val written = HashSet<String>()

    @Synchronized
    fun clipEnded(case: CallTest.Case, lines: Int) {
        finish(timedOut = true, heard = "", answer = "")
        current = case
        clipEnd = now()
        firstSound = null
        firstAnswer = null
        tokensAtStart = runCatching { app.geeg.llama.PhoneTokens.totals() }.getOrNull()
        linesAtStart = lines
        sawThinking = false
    }

    @Synchronized
    fun onState(state: CallState) {
        val case = current ?: return
        val t = now()
        if (state.phase != CallPhase.LISTENING) sawThinking = true
        if (state.phase == CallPhase.SPEAKING && firstSound == null) firstSound = t - clipEnd
        if (firstAnswer == null && state.phase != CallPhase.LISTENING && withoutFillers(state.said).isNotBlank()) firstAnswer = t - clipEnd
        val fresh = state.lines.drop(linesAtStart)
        val answerAt = fresh.indexOfLast { it.role == app.geeg.providers.ChatMessage.Role.ASSISTANT }
        if (answerAt >= 0 && state.phase == CallPhase.LISTENING && sawThinking) {
            val heard = fresh.take(answerAt).lastOrNull { it.role == app.geeg.providers.ChatMessage.Role.USER }?.text.orEmpty()
            if (firstAnswer == null) firstAnswer = t - clipEnd
            write(case, heard, fresh[answerAt].text, firstSound, t - clipEnd, timedOut = false)
            current = null
        }
    }

    /** Call at the end: a question still open is written as timed out. */
    @Synchronized
    fun close() = finish(timedOut = true, heard = "", answer = "")

    private fun finish(timedOut: Boolean, heard: String, answer: String) {
        val case = current ?: return
        write(case, heard, answer, firstSound, null, timedOut)
        current = null
    }

    private fun write(case: CallTest.Case, heard: String, answer: String, first: Long?, total: Long?, timedOut: Boolean) {
        if (!written.add(case.id)) return
        val tokens = tokensAtStart?.let { before ->
            runCatching { app.geeg.llama.PhoneTokens.totals() }.getOrNull()?.let { after -> LongArray(4) { after[it] - before[it] } }
        }
        val line = CallTest.resultLine(run, case, heard, answer, first, total, System.currentTimeMillis(), timedOut, firstAnswer, tokens)
        runCatching { run.results.appendText(line + "\n") }.onFailure { CallLog.problem("call test: result not written", it) }
        CallLog.info("call test ${case.id} (level ${case.level}): ${if (timedOut) "timed out" else "answered"} in ${total ?: "-"} ms")
    }
}

private val CALL_FILLERS = Regex("""\b(?:Mm, one sec\.|Let me think\.|Okay, hang on\.|Hmm, good question\.|Let me look further\.)""")

/** What Geeg has said this turn without the filler phrases CallSession speaks while it thinks. */
internal fun withoutFillers(said: String): String = said.replace(CALL_FILLERS, "").trim()
