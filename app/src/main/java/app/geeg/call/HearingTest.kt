package app.geeg.call

import java.io.File
import kotlinx.coroutines.withTimeoutOrNull

/**
 * The hearing test: plays the same recorded sentences into each hearing engine, as if spoken into
 * the microphone at normal pace, and measures how fast and how right each one is.
 *
 * Put 16 kHz mono 16-bit WAV files in `<app files>/bench/`, each with a `.txt` of what is said in
 * it. One sentence (one turn) per file works best. Results go to `bench/results.txt` and logcat.
 */
class HearingTest(private val benchDir: File, private val log: (String) -> Unit = CallLog::info) {

    /** One engine's result on one file. */
    data class Run(
        val engine: String,
        val file: String,
        val heard: String,
        val expected: String,
        /** Word error rate, 0 = perfect. */
        val wer: Double,
        /** From the end of the speech in the file to the final words, in ms; null if nothing was heard. */
        val endDelayMs: Long?,
        /** From the start of the file to the first words so far, in ms. */
        val firstWordsMs: Long?,
    )

    fun clips(): List<Pair<File, String>> =
        benchDir.listFiles { f -> f.extension.equals("wav", ignoreCase = true) }.orEmpty()
            .sortedBy { it.name }
            .map { it to File(it.parentFile, it.nameWithoutExtension + ".txt").takeIf(File::isFile)?.readText().orEmpty().trim() }

    /** Runs [ears] (built for each clip around its [WavMic]) on every clip. */
    suspend fun run(engine: String, ears: (WavMic) -> Ears): List<Run> = clips().map { (wav, expected) ->
        val mic = WavMic(wav)
        val start = System.nanoTime()
        var firstWords: Long? = null
        var lastFinalAt = 0L
        val finals = mutableListOf<String>()
        withTimeoutOrNull(TIMEOUT_MS) {
            ears(mic).hear().collect { heard ->
                when (heard) {
                    is Heard.Partial -> if (firstWords == null) firstWords = (System.nanoTime() - start) / 1_000_000
                    is Heard.Final -> {
                        finals += heard.text
                        lastFinalAt = System.nanoTime()
                        if (firstWords == null) firstWords = (lastFinalAt - start) / 1_000_000
                    }
                    Heard.SpeechStarted -> Unit
                }
            }
        }
        val heard = finals.joinToString(" ")
        val endDelay = if (lastFinalAt != 0L && mic.audioEndedAt != 0L) (lastFinalAt - mic.audioEndedAt) / 1_000_000 else null
        Run(engine, wav.name, heard, expected, wordErrorRate(expected, heard), endDelay, firstWords).also {
            log("hearing test $engine ${wav.name}: wer=${"%.2f".format(it.wer)} end=${it.endDelayMs} ms first=${it.firstWordsMs} ms \"$heard\"")
        }
    }

    /** Writes a short table of every run plus each engine's averages; returns it. */
    fun report(runs: List<Run>): String = buildString {
        appendLine("engine\tfile\twer\tend_delay_ms\tfirst_words_ms\theard")
        runs.forEach { appendLine("${it.engine}\t${it.file}\t${"%.2f".format(it.wer)}\t${it.endDelayMs}\t${it.firstWordsMs}\t${it.heard}") }
        appendLine()
        summary(runs).forEach { appendLine(it) }
    }.also { File(benchDir, "results.txt").writeText(it) }

    companion object {
        private const val TIMEOUT_MS = 120_000L

        /** One line per engine: average word error rate and median end delay. */
        fun summary(runs: List<Run>): List<String> = runs.groupBy { it.engine }.map { (engine, list) ->
            val wer = list.map { it.wer }.average()
            val delays = list.mapNotNull { it.endDelayMs }.sorted()
            val median = if (delays.isEmpty()) "none" else "${delays[delays.size / 2]} ms"
            val missed = list.count { it.endDelayMs == null }
            "$engine: words wrong ${"%.1f".format(wer * 100)}%, answer starts after ${median} (median), missed $missed/${list.size}"
        }

        /** Words in lower case with punctuation removed, for a fair comparison. */
        fun words(text: String): List<String> =
            text.lowercase().replace(Regex("[^a-z0-9' ]"), " ").split(' ').filter { it.isNotBlank() }

        /** Word error rate: edits (swap, add, drop) to turn [expected] into [heard], over its word count. */
        fun wordErrorRate(expected: String, heard: String): Double {
            val a = words(expected)
            val b = words(heard)
            if (a.isEmpty()) return if (b.isEmpty()) 0.0 else 1.0
            var prev = IntArray(b.size + 1) { it }
            for (i in 1..a.size) {
                val cur = IntArray(b.size + 1)
                cur[0] = i
                for (j in 1..b.size) {
                    val cost = if (a[i - 1] == b[j - 1]) 0 else 1
                    cur[j] = minOf(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
                }
                prev = cur
            }
            return prev[b.size].toDouble() / a.size
        }
    }
}
