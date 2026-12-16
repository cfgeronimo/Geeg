package app.geeg.mind

/**
 * "Remind me to … when I get home / next time we talk" (prospective memory, base memory "C"). Kept
 * as `plan` items in sorted memory and brought up once, on the first turn where the condition holds:
 * "home" means the phone is on the home Wi-Fi ([app.geeg.local.HomePlace]); "next time we talk" means at least [gapMillis] later. Geeg has
 * no background trigger yet: the reminder comes when cfg next talks to Geeg.
 */
class Intentions(
    private val memory: MemoryStore,
    private val now: () -> Long = System::currentTimeMillis,
    private val atHome: () -> Boolean = { false },
    private val gapMillis: Long = 2 * 60 * 1000L,
) {
    /** A reply when [text] asks for such a reminder, else null. */
    fun capture(text: String): String? {
        val t = text.trim().trimEnd('.', '!').replace(Regex("\\s+"), " ")
        val (what, whenSaid) = FORWARD.find(t)?.let { it.groupValues[1].trim() to it.groupValues[2] }
            ?: BACKWARD.find(t)?.let { it.groupValues[2].trim() to it.groupValues[1] }
            ?: return null
        val home = whenSaid.lowercase().contains("home")
        memory.add(MemoryCategory.PLAN, (if (home) HOME else NEXT) + what, now())
        return if (home) "Okay, I'll remind you to $what when you're home." else "Okay, I'll remind you to $what next time we talk."
    }

    /** Reminders whose time has come; each is given once and then removed. */
    fun due(): List<String> {
        val t = now()
        val ready = memory.all().filter { it.category == MemoryCategory.PLAN }.filter {
            (it.text.startsWith(NEXT) && t - it.at >= gapMillis) || (it.text.startsWith(HOME) && atHome())
        }
        ready.forEach { memory.forget(it.id) }
        return ready.map { it.text.substringAfter(": ") }
    }

    private companion object {
        const val HOME = "When home: "
        const val NEXT = "Next time we talk: "
        const val WHEN = "(when i(?: get| am|'m) home|when i'?m back home|when i get back home|next time (?:we talk|i talk to you|i call you|i open the chat|we chat))"
        val FORWARD = Regex("^remind me (?:to )?(.+?) $WHEN$", RegexOption.IGNORE_CASE)
        val BACKWARD = Regex("^$WHEN,? remind me (?:to )?(.+)$", RegexOption.IGNORE_CASE)
    }
}
