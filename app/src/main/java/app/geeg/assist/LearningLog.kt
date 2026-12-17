package app.geeg.assist

/**
 * How Geeg gets better with use, on the phone only:
 * - every task ends with an [Outcome]: it worked, it failed, or cfg corrected it;
 * - a correction is kept as a lesson ("not that Alien, the 1979 one") that can go into the prompt;
 * - a request that ran the same command successfully [SHORTCUT_AFTER] times becomes a learned
 *   shortcut, so next time Geeg skips the model and runs it straight away;
 * - a shortcut never skips a confirmation: risky commands ([RiskyAction]) still ask first;
 * - [summary] is the "what I learned" view, and [forget] / [wipe] remove entries.
 *
 * Saved as plain lines through [Storage]; the phase B SQLite memory can take this over later.
 */
class LearningLog(private val storage: Storage = Storage.InMemory()) {

    enum class Outcome { WORKED, FAILED, CORRECTED }

    data class Record(val request: String, val command: String, val outcome: Outcome, val note: String = "")

    interface Storage {
        fun load(): List<String>
        fun save(lines: List<String>)

        class InMemory(private var lines: List<String> = emptyList()) : Storage {
            override fun load() = lines
            override fun save(lines: List<String>) { this.lines = lines }
        }
    }

    private val records: MutableList<Record> = storage.load().mapNotNull(::decode).toMutableList()

    val all: List<Record> get() = records.toList()

    fun record(request: String, command: String, outcome: Outcome, note: String = "") {
        records += Record(AnswerCache.key(request), command.trim(), outcome, note.trim())
        while (records.size > MAX_RECORDS) records.removeAt(0)
        persist()
    }

    /**
     * The command learned for this request, or null. Needs [SHORTCUT_AFTER] successes in a row
     * for the same command; any failure or correction since then resets it.
     */
    fun shortcutFor(request: String): String? {
        val key = AnswerCache.key(request)
        val mine = records.filter { it.request == key }
        val streak = mine.asReversed().takeWhile { it.outcome == Outcome.WORKED }
        val command = streak.firstOrNull()?.command ?: return null
        val same = streak.takeWhile { it.command == command }.size
        return if (same >= SHORTCUT_AFTER) command else null
    }

    /** True when the shortcut can run with no question; risky ones must still be confirmed. */
    fun shortcutRunsWithoutAsking(request: String): Boolean =
        shortcutFor(request) != null && !RiskyAction.needsConfirm(request)

    /** Latest corrections, newest first, for the system prompt. */
    fun lessons(limit: Int = 5): List<String> =
        records.asReversed().filter { it.outcome == Outcome.CORRECTED && it.note.isNotEmpty() }
            .map { it.note }.distinct().take(limit)

    /** The "what I learned" view. */
    fun summary(): List<String> {
        val shortcuts = records.map { it.request }.distinct()
            .mapNotNull { r -> shortcutFor(r)?.let { "Shortcut: \"$r\" → $it" } }
        return shortcuts + lessons(MAX_RECORDS).map { "Lesson: $it" }
    }

    /** Forget everything about one request. */
    fun forget(request: String) {
        val key = AnswerCache.key(request)
        records.removeAll { it.request == key }
        persist()
    }

    fun wipe() {
        records.clear()
        persist()
    }

    private fun persist() = storage.save(records.map(::encode))

    companion object {
        const val SHORTCUT_AFTER = 3
        const val MAX_RECORDS = 500

        private fun esc(s: String) = s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")
        private fun unesc(s: String) = buildString {
            var i = 0
            while (i < s.length) {
                val c = s[i]
                if (c == '\\' && i + 1 < s.length) {
                    append(when (s[i + 1]) { 't' -> '\t'; 'n' -> '\n'; else -> s[i + 1] }); i += 2
                } else { append(c); i++ }
            }
        }

        internal fun encode(r: Record) = listOf(r.request, r.command, r.outcome.name, r.note).joinToString("\t", transform = ::esc)

        internal fun decode(line: String): Record? {
            val parts = line.split('\t').map(::unesc)
            if (parts.size != 4) return null
            val outcome = runCatching { Outcome.valueOf(parts[2]) }.getOrNull() ?: return null
            return Record(parts[0], parts[1], outcome, parts[3])
        }
    }
}
