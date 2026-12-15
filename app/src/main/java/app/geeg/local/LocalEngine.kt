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
}

/**
 * llama.cpp on the phone's CPU. Keeps the last model loaded (loading takes seconds) and answers
 * one conversation at a time.
 */
class LlamaEngine(
    private val contextTokens: Int = CONTEXT_TOKENS,
    private val threads: Int = THREADS,
    private val dispatcher: CoroutineDispatcher = Dispatchers.Default,
) : LocalEngine {
    private val lock = Mutex()
    private var loaded: Pair<File, LlamaModel>? = null

    override suspend fun chat(model: File, messages: List<Pair<String, String>>, maxTokens: Int): String =
        withModel(model) { llama -> llama.chat(messages.map { it.first }, messages.map { it.second }, maxTokens) }

    override suspend fun chatStream(
        model: File,
        messages: List<Pair<String, String>>,
        maxTokens: Int,
        onText: (String) -> Unit,
    ): String = withModel(model) { llama ->
        llama.chatStreaming(messages.map { it.first }, messages.map { it.second }, maxTokens, onText)
    }

    private suspend fun withModel(model: File, block: (LlamaModel) -> String): String =
        lock.withLock {
            withContext(dispatcher) {
                val llama = modelFor(model)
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
        val llama = LlamaModel.load(file.absolutePath, contextTokens, threads)
        loaded = file to llama
        return llama
    }

    companion object {
        const val CONTEXT_TOKENS = 4096
        const val THREADS = 4
    }
}
