package app.geeg.mind

/**
 * Lessons learned (Reflexion idea, BASE_MEMORY "B"): when cfg corrects Geeg or a tool fails, code
 * writes a one-line lesson into sorted memory, found again by keyword next time. A daily
 * [Reflection] merges repeats and drops old unused lessons; nothing of cfg's is touched.
 */
class Lessons(private val memory: MemoryStore, private val now: () -> Long = System::currentTimeMillis) {

    /** cfg's [reply] corrects Geeg's [previous] answer: keep what was wrong and what cfg said. */
    fun fromCorrection(previous: String?, reply: String): Boolean {
        if (previous.isNullOrBlank() || !CORRECTION.containsMatchIn(reply.trim().lowercase())) return false
        memory.add(MemoryCategory.LESSON, "cfg corrected \"${previous.trim().take(80)}\" with \"${reply.trim().take(100)}\".", now())
        return true
    }

    /** A tool failed for [request]: next time, say so early or try another way. */
    fun fromToolFailure(request: String, tool: String, said: String) {
        memory.add(MemoryCategory.LESSON, "\"${request.trim().take(80)}\" failed with $tool (${said.take(60)}); try another way or say so early.", now())
    }

    private companion object {
        val CORRECTION = Regex(
            """^(no[,.!]|nope|wrong|that'?s (wrong|not (right|it|what i))|not what i (said|meant|asked)|i said\b|i meant\b|actually[, ]|you misheard|that'?s incorrect)""",
        )
    }
}

/** Once a day: merge identical lessons (keep the newest) and drop unused lessons older than [maxAgeDays]. */
object Reflection {
    private const val DAY = 24 * 60 * 60 * 1000L

    fun run(memory: MemoryStore, now: Long, maxAgeDays: Int = 30): Int {
        val lessons = memory.all().filter { it.category == MemoryCategory.LESSON }
        val drop = HashSet<Long>()
        lessons.groupBy { it.text }.values.forEach { same -> same.sortedByDescending { it.at }.drop(1).forEach { drop += it.id } }
        lessons.filter { it.uses == 0 && now - it.at > maxAgeDays * DAY }.forEach { drop += it.id }
        drop.forEach(memory::forget)
        return drop.size
    }
}
