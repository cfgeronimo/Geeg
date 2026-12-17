package app.geeg.mind

import app.geeg.conversation.Line
import java.io.File

/**
 * Plan 7.8 (H12): what cfg told Geeg to forget stays forgotten everywhere. The note itself is
 * deleted as before; here only a fingerprint of its key words is kept (hashes, never the words),
 * so chat lines that say the same thing can be hidden from search, from the laptop's copy and from
 * what the model is shown. Hiding can be undone by deleting the file; nothing in the chat history
 * is erased. Remove: delete this file and its lines in AppContainer, FiledNotes and ChatSync.
 */
class Forgotten(private val file: File? = null) {
    private val keys = LinkedHashSet<Set<Int>>()

    init {
        runCatching {
            file?.takeIf { it.isFile }?.forEachLine { raw ->
                raw.split(' ').mapNotNull { it.toIntOrNull() }.toSet().takeIf { it.isNotEmpty() }?.let { keys += it }
            }
        }
    }

    val size: Int get() = synchronized(keys) { keys.size }

    /** Remembers the fingerprint of [text]. Texts with fewer than two telling words are too vague to match on. */
    fun add(text: String): Boolean {
        val key = fingerprint(text)
        if (key.size < MIN_WORDS) return false
        synchronized(keys) {
            if (!keys.add(key)) return true
            runCatching { file?.appendText(key.joinToString(" ") + "\n") }
        }
        return true
    }

    /** True when [text] says something cfg had Geeg forget: it holds every key word of a forgotten item. */
    fun covers(text: String): Boolean {
        val words = fingerprint(text)
        if (words.size < MIN_WORDS) return false
        return synchronized(keys) { keys.any { words.containsAll(it) } }
    }

    /** The ids of the chat lines to hide. */
    fun hidden(lines: List<Line>): List<Long> = lines.filter { covers(it.message.text) }.map { it.id }

    companion object {
        const val MIN_WORDS = 2
        /** Put in place of a hidden line's text when it is sent or shown. */
        const val PLACEHOLDER = "[forgotten]"

        fun fingerprint(text: String): Set<Int> = MemoryText.words(text).map { ("geeg:" + it).hashCode() }.toSet()
    }
}
