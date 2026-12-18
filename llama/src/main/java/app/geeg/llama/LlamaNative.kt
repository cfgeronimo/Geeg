package app.geeg.llama

/** The raw JNI calls into llama.cpp. Use [LlamaModel], which owns a handle and its lifetime. */
internal object LlamaNative {
    init {
        System.loadLibrary("geeg_llama")
    }

    external fun load(path: String, nCtx: Int, nThreads: Int): Long
    external fun chat(handle: Long, roles: Array<String>, texts: Array<String>, maxTokens: Int): ByteArray
    external fun chatStream(
        handle: Long,
        roles: Array<String>,
        texts: Array<String>,
        maxTokens: Int,
        sink: PieceSink,
    ): ByteArray

    external fun chatGrammar(handle: Long, roles: Array<String>, texts: Array<String>, maxTokens: Int, grammar: String): ByteArray

    external fun lastTokens(handle: Long): IntArray
    external fun saveStart(handle: Long, path: String): Int
    external fun loadStart(handle: Long, path: String): Int
    external fun cancel(handle: Long)
    external fun free(handle: Long)
}

/**
 * Token counts of the phone model, for the batch reports (cfg, Dec 16: "token usage should be
 * reported"). [last] is the latest answer; the totals add up every answer since the app started.
 * "read" is prompt tokens read now (prompt minus reused).
 */
object PhoneTokens {
    data class Count(val prompt: Int, val reused: Int, val written: Int) {
        val read: Int get() = prompt - reused
    }

    @Volatile var last: Count = Count(0, 0, 0)
        private set
    @Volatile var answers: Long = 0
        private set
    @Volatile var totalPrompt: Long = 0
        private set
    @Volatile var totalReused: Long = 0
        private set
    @Volatile var totalWritten: Long = 0
        private set

    @Synchronized
    fun record(count: Count) {
        last = count
        answers++
        totalPrompt += count.prompt
        totalReused += count.reused
        totalWritten += count.written
    }

    /** prompt, reused, written: the totals so far, to take a difference around a test case. */
    fun totals(): LongArray = synchronized(this) { longArrayOf(totalPrompt, totalReused, totalWritten, answers) }
}

/** Receives the answer's text as it is written, as UTF-8. Returns false to stop. */
fun interface PieceSink {
    fun onPiece(utf8: ByteArray): Boolean
}

/**
 * One loaded GGUF model. [chat] blocks until the answer is complete; call it off the main thread,
 * one at a time. [cancel] may be called from any thread and makes a running [chat] return early.
 */
class LlamaModel private constructor(private var handle: Long) : AutoCloseable {

    fun chat(roles: List<String>, texts: List<String>, maxTokens: Int): String {
        check(handle != 0L) { "model is closed" }
        val bytes = LlamaNative.chat(handle, roles.toTypedArray(), texts.toTypedArray(), maxTokens)
        recordTokens()
        return bytes.toString(Charsets.UTF_8)
    }

    /** As [chat], with the answer held to a llama.cpp GBNF [grammar]. */
    fun chatGrammar(roles: List<String>, texts: List<String>, maxTokens: Int, grammar: String): String {
        check(handle != 0L) { "model is closed" }
        return LlamaNative.chatGrammar(handle, roles.toTypedArray(), texts.toTypedArray(), maxTokens, grammar).toString(Charsets.UTF_8)
            .also { recordTokens() }
    }

    /** As [chat], and gives each new piece of text to [onText] while it is written. */
    fun chatStreaming(roles: List<String>, texts: List<String>, maxTokens: Int, onText: (String) -> Unit): String {
        check(handle != 0L) { "model is closed" }
        val sink = PieceSink { bytes ->
            onText(bytes.toString(Charsets.UTF_8))
            true
        }
        return LlamaNative.chatStream(handle, roles.toTypedArray(), texts.toTypedArray(), maxTokens, sink)
            .toString(Charsets.UTF_8).also { recordTokens() }
    }

    private fun recordTokens() {
        runCatching { LlamaNative.lastTokens(handle) }.getOrNull()?.takeIf { it.size == 3 }
            ?.let { PhoneTokens.record(PhoneTokens.Count(it[0], it[1], it[2])) }
    }

    /**
     * Writes what was read of the last conversation's start to [path], for [loadStart] after the app
     * starts again. Returns the tokens written, -1 when the file is still good enough, 0 when it could
     * not be written. Like [chat], never while another call into this model runs.
     */
    fun saveStart(path: String): Int {
        check(handle != 0L) { "model is closed" }
        return LlamaNative.saveStart(handle, path)
    }

    /** Takes the start in [path] (see [saveStart]) as already read. Returns its tokens, 0 when there is none to use. */
    fun loadStart(path: String): Int {
        check(handle != 0L) { "model is closed" }
        return LlamaNative.loadStart(handle, path)
    }

    fun cancel() {
        if (handle != 0L) LlamaNative.cancel(handle)
    }

    override fun close() {
        if (handle != 0L) LlamaNative.free(handle)
        handle = 0L
    }

    companion object {
        /** Throws [IllegalStateException] when the file cannot be loaded or memory runs out. */
        fun load(path: String, contextTokens: Int, threads: Int): LlamaModel =
            LlamaModel(LlamaNative.load(path, contextTokens, threads))
    }
}
