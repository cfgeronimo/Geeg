package app.geeg.assist

/**
 * Keeps recent answers in memory so the same question asked again ("what's the weather?") is
 * answered at once, with no model run or fetch. Each entry lives as long as its [SearchGate.Freshness].
 * Holds at most [capacity] entries, dropping the least recently used. Nothing is written to disk.
 */
class AnswerCache(
    private val capacity: Int = 64,
    private val now: () -> Long = System::currentTimeMillis,
) {
    data class Entry(val answer: String, val sources: List<String>, val expiresAt: Long)

    private val map = object : LinkedHashMap<String, Entry>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, Entry>?) = size > capacity
    }

    @Synchronized
    fun get(question: String): Entry? {
        val key = key(question)
        val entry = map[key] ?: return null
        if (now() >= entry.expiresAt) {
            map.remove(key)
            return null
        }
        return entry
    }

    @Synchronized
    fun put(question: String, answer: String, sources: List<String>, freshness: SearchGate.Freshness) {
        map[key(question)] = Entry(answer, sources, now() + freshness.ttlMillis)
    }

    @Synchronized
    fun clear() = map.clear()

    @get:Synchronized
    val size: Int get() = map.size

    companion object {
        /** Same words, any case, punctuation or filler, give the same key. */
        fun key(question: String): String =
            QueryRewriter.clean(question).lowercase().replace(Regex("""[^a-z0-9 ]"""), "")
                .split(' ').filter { it.isNotBlank() }.joinToString(" ")
    }
}
