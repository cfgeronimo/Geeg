package app.geeg.local

import app.geeg.llama.LlamaModel
import java.io.File
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.launch
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

/** Runs a conversation through a model file on the phone. */
fun interface LocalEngine {
    /**
     * [messages] are (role, text) pairs with roles system, user and assistant. Throws
     * [IllegalStateException] when the model cannot load or answer. Cancelling stops the model.
     */
    suspend fun chat(model: File, messages: List<Pair<String, String>>, maxTokens: Int): String

    /** As [chat], and gives each new piece of text to [onText] while it is written. */
    suspend fun chatStream(
        model: File,
        messages: List<Pair<String, String>>,
        maxTokens: Int,
        onText: (String) -> Unit,
    ): String = chat(model, messages, maxTokens).also(onText)

    /** As [chat], with the answer held to a llama.cpp GBNF [grammar]; engines without grammars just chat. */
    suspend fun chatGrammar(model: File, messages: List<Pair<String, String>>, maxTokens: Int, grammar: String): String =
        chat(model, messages, maxTokens)

    /**
     * Loads [model] and reads the start of [messages] (all but the last), so the next answer that
     * begins the same way starts sooner. Does nothing where an engine cannot do that.
     */
    suspend fun warmUp(model: File, messages: List<Pair<String, String>>) = Unit

    /**
     * As [warmUp], and an engine that can keeps what it read on the phone's storage, so the next
     * start of the app has less to read (see [PhoneStart]).
     */
    suspend fun warmUpAndKeep(model: File, messages: List<Pair<String, String>>) = warmUp(model, messages)
}

/**
 * llama.cpp on the phone's CPU. Keeps the last model loaded (loading takes seconds) and answers
 * one conversation at a time.
 */
class LlamaEngine(
    private val contextTokens: Int = CONTEXT_TOKENS,
    private val threads: Int = THREADS,
    private val dispatcher: CoroutineDispatcher = Dispatchers.Default,
    /** Where what was read of a conversation's start is kept between starts of the app ([PhoneStart]); null = nowhere. */
    private val startDir: File? = null,
) : LocalEngine {
    private val lock = Mutex()
    private var loaded: Pair<File, LlamaModel>? = null

    override suspend fun chat(model: File, messages: List<Pair<String, String>>, maxTokens: Int): String =
        withModel(model) { llama -> llama.chat(messages.map { it.first }, messages.map { it.second }, maxTokens) }

    override suspend fun chatGrammar(model: File, messages: List<Pair<String, String>>, maxTokens: Int, grammar: String): String =
        withModel(model) { llama -> llama.chatGrammar(messages.map { it.first }, messages.map { it.second }, maxTokens, grammar) }

    override suspend fun chatStream(
        model: File,
        messages: List<Pair<String, String>>,
        maxTokens: Int,
        onText: (String) -> Unit,
    ): String = withModel(model) { llama ->
        llama.chatStreaming(messages.map { it.first }, messages.map { it.second }, maxTokens, onText)
    }

    override suspend fun warmUp(model: File, messages: List<Pair<String, String>>) {
        withModel(model) { llama -> llama.chat(messages.map { it.first }, messages.map { it.second }, 0) }
    }

    override suspend fun warmUpAndKeep(model: File, messages: List<Pair<String, String>>) {
        withModel(model) { llama ->
            llama.chat(messages.map { it.first }, messages.map { it.second }, 0).also { keepStart(model, llama) }
        }
    }

    /** Writes what [llama] just read to its start file, unless the file still fits; older files go. */
    private fun keepStart(model: File, llama: LlamaModel) {
        val dir = startDir ?: return
        val kept = PhoneStart.file(dir, model, contextTokens)
        val start = System.nanoTime()
        val tokens = runCatching {
            dir.mkdirs()
            llama.saveStart(kept.absolutePath)
        }.getOrDefault(0)
        if (tokens > 0) PhoneStart.stale(dir, kept).forEach { it.delete() }
        note(
            when {
                tokens > 0 -> "start kept: $tokens tokens, ${kept.length() / 1_000_000} MB, ${(System.nanoTime() - start) / 1_000_000} ms"
                tokens < 0 -> "start kept: the file still fits"
                else -> "start not kept"
            },
        )
    }

    /** After loading: what this model read of its system prompt before the app last stopped, if it was kept. */
    private fun takeStart(model: File, llama: LlamaModel) {
        val kept = PhoneStart.file(startDir ?: return, model, contextTokens)
        if (!kept.isFile) return
        val start = System.nanoTime()
        val tokens = runCatching { llama.loadStart(kept.absolutePath) }.getOrDefault(0)
        if (tokens <= 0) kept.delete()
        note("start taken: $tokens tokens, ${kept.length() / 1_000_000} MB, ${(System.nanoTime() - start) / 1_000_000} ms")
    }

    private fun note(text: String) {
        runCatching { android.util.Log.i("GeegCall", text) }
    }

    private suspend fun withModel(model: File, block: (LlamaModel) -> String): String =
        lock.withLock {
            val loading = loaded?.first != model
            if (loading) app.geeg.providers.step(app.geeg.providers.Steps.LOADING_MODEL)
            withContext(dispatcher) {
                val llama = modelFor(model)
                if (loading) app.geeg.providers.step(app.geeg.providers.Steps.READING)
                // A blocking native call cannot see coroutine cancellation, so a watcher passes it on.
                val watcher = launch(start = CoroutineStart.UNDISPATCHED) {
                    try {
                        awaitCancellation()
                    } finally {
                        llama.cancel()
                    }
                }
                try {
                    block(llama)
                } finally {
                    watcher.cancel()
                }
            }
        }

    private fun modelFor(file: File): LlamaModel {
        loaded?.let { (path, llama) -> if (path == file) return llama else llama.close() }
        loaded = null
        val start = System.nanoTime()
        val llama = LlamaModel.load(file.absolutePath, contextTokens, threads)
        runCatching {
            android.util.Log.i("GeegCall", "model ${file.name} loaded in ${(System.nanoTime() - start) / 1_000_000} ms")
        }
        takeStart(file, llama)
        loaded = file to llama
        return llama
    }

    companion object {
        const val CONTEXT_TOKENS = 4096

        /** Threads for the phone model: one per fast core, read from the phone when it starts. */
        val THREADS: Int by lazy { fastCoreThreads(readCoreCapacities()) }

        private fun readCoreCapacities(): List<Int> =
            (0 until Runtime.getRuntime().availableProcessors()).mapNotNull { cpu ->
                runCatching {
                    File("/sys/devices/system/cpu/cpu$cpu/cpu_capacity").readText().trim().toInt()
                }.getOrNull()
            }
    }
}

/**
 * How many threads to give the model, given each core's capacity (0..1024). Only the fast cores
 * help: on the OnePlus N30 (two fast, six slow) 2 threads read 13 tokens/s and 4 threads only 6.5,
 * because the slow cores hold the fast ones back. Counts the cores within 80% of the fastest,
 * between 2 and 4. When the capacities are unknown, 2.
 */
internal fun fastCoreThreads(capacities: List<Int>): Int {
    val top = capacities.maxOrNull() ?: return 2
    if (top <= 0) return 2
    return capacities.count { it * 5 >= top * 4 }.coerceIn(2, 4)
}
