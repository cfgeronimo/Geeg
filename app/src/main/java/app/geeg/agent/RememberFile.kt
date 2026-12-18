package app.geeg.agent

import app.geeg.mind.MemoryCategory
import app.geeg.mind.MemoryStore
import app.geeg.mind.Secrets

/**
 * Facts handed to Geegee in a file at install (files/remember.txt, read once and deleted, like the
 * laptop link): one per line, "+ " to keep a fact, "- " to retire the fact with exactly that text.
 * For what cfg said while asking for a build ("I no longer use Spotify"), so he need not say it
 * to the phone again. Pure, so it is tested.
 */
object RememberFile {
    data class Done(val added: Int, val retired: Int)

    fun apply(text: String, memory: MemoryStore, now: Long): Done {
        var added = 0
        var retired = 0
        for (raw in text.lines()) {
            // A file written on Windows may start with a byte order mark; it is not part of the first line.
            val line = raw.trim().trimStart('\uFEFF').trim()
            val fact = line.drop(1).trim()
            if (fact.isEmpty() || fact.length > MAX_CHARS) continue
            when (line.first()) {
                '+' -> if (!Secrets.looksSecret(fact) && memory.current().none { it.text.trim().equals(fact, ignoreCase = true) }) {
                    memory.add(MemoryCategory.FACT, fact, now)
                    added++
                }
                '-' -> memory.current().filter { it.text.trim().equals(fact, ignoreCase = true) }.forEach {
                    memory.supersede(it.id, now)
                    retired++
                }
            }
        }
        return Done(added, retired)
    }

    private const val MAX_CHARS = 600
}
