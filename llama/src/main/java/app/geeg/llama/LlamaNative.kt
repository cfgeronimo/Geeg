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

    external fun cancel(handle: Long)
    external fun free(handle: Long)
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
        return bytes.toString(Charsets.UTF_8)
    }

    /** As [chat], with the answer held to a llama.cpp GBNF [grammar]. */
    fun chatGrammar(roles: List<String>, texts: List<String>, maxTokens: Int, grammar: String): String {
        check(handle != 0L) { "model is closed" }
        return LlamaNative.chatGrammar(handle, roles.toTypedArray(), texts.toTypedArray(), maxTokens, grammar).toString(Charsets.UTF_8)
    }

    /** As [chat], and gives each new piece of text to [onText] while it is written. */
    fun chatStreaming(roles: List<String>, texts: List<String>, maxTokens: Int, onText: (String) -> Unit): String {
        check(handle != 0L) { "model is closed" }
        val sink = PieceSink { bytes ->
            onText(bytes.toString(Charsets.UTF_8))
            true
        }
        return LlamaNative.chatStream(handle, roles.toTypedArray(), texts.toTypedArray(), maxTokens, sink)
            .toString(Charsets.UTF_8)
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
