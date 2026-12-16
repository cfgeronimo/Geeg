package app.geeg.mind

import app.geeg.providers.ChatMessage
import java.io.File
import java.time.Instant
import java.time.ZoneId

/**
 * Base know-how (MIND_SPEC M1) and conversation cues (M4), worked out by code each turn and given to
 * the model as a few short lines. Kept tiny: the N30 reads about 13 tokens a second.
 */
object Playbook {
    private const val PATH = "mind/playbook.md"

    private class Parsed(val base: String, val sections: List<Pair<Regex, String>>)

    @Volatile private var parsed: Parsed? = null

    /** The app gives the asset's text at start. Unit tests on the laptop read the same file from the source tree. */
    fun use(markdown: String) {
        parsed = parse(markdown)
    }

    private fun current(): Parsed = parsed ?: parse(
        listOf("src/main/assets/$PATH", "app/src/main/assets/$PATH").map(::File).firstOrNull { it.isFile }?.readText().orEmpty(),
    ).also { parsed = it }

    /**
     * The one playbook file, shared with the laptop app (assets/mind/playbook.md): "## name", an optional
     * "when:" line (a regular expression tested against the lowercased request), then the text. The
     * phone takes "base" and the sections that have a "when:"; "work:" lines are for worker phones.
     */
    private fun parse(markdown: String): Parsed {
        var base = ""
        val sections = ArrayList<Pair<Regex, String>>()
        for (block in markdown.split(Regex("""(?m)^## """)).drop(1)) {
            val lines = block.lines()
            val name = lines.first().trim()
            val body = lines.drop(1).map { it.trim() }.filter { it.isNotEmpty() }
            val text = body.filterNot { it.startsWith("when:") || it.startsWith("work:") }.joinToString(" ")
            val whenLine = body.firstOrNull { it.startsWith("when:") }?.removePrefix("when:")?.trim()
            when {
                name == "base" -> base = text
                whenLine != null && text.isNotEmpty() -> runCatching { Regex(whenLine) }.getOrNull()?.let { sections += it to text }
            }
        }
        return Parsed(base, sections)
    }

    val base: String get() = current().base

    /** The one section that fits [text], or null. */
    fun sectionFor(text: String): String? {
        val t = text.lowercase()
        return current().sections.firstOrNull { it.first.containsMatchIn(t) }?.second
    }

    /** Every "when:" section in file order, for tests. */
    internal fun sections(): List<Pair<String, String>> = current().sections.map { it.first.pattern to it.second }

    const val ASSET = PATH
}

class Cues(private val zone: ZoneId = ZoneId.systemDefault()) {
    private var day = ""
    private val mentioned = ArrayList<String>()

    /** Lines for this turn: time of day, pace, an open question, what cfg mentioned today, the fitting playbook. */
    fun lines(conversation: List<ChatMessage>, now: Long, call: Boolean): List<String> {
        val latest = conversation.lastOrNull { it.role == ChatMessage.Role.USER }?.text.orEmpty()
        noteSmallTalk(latest, now)
        val out = ArrayList<String>()
        val hour = Instant.ofEpochMilli(now).atZone(zone).hour
        out += "It's " + when (hour) {
            in 5..11 -> "morning"
            in 12..16 -> "afternoon"
            in 17..21 -> "evening"
            else -> "late night"
        } + (if (call) ", on a voice call." else ", in the text chat.")
        val recentUser = conversation.filter { it.role == ChatMessage.Role.USER }.takeLast(3)
        if (recentUser.size == 3 && recentUser.all { it.text.trim().split(' ').size <= 4 }) {
            out += "cfg is being brief: answer in one short sentence."
        }
        val lastGeeg = conversation.dropLast(1).lastOrNull()?.takeIf { it.role == ChatMessage.Role.ASSISTANT }?.text
        if (lastGeeg != null && lastGeeg.trimEnd().endsWith("?")) {
            out += "Your last message asked: \"${lastGeeg.trim().takeLast(120)}\" Read cfg's reply as the answer to it."
        }
        synchronized(mentioned) {
            mentioned.filter { it != latest }.takeLast(3).takeIf { it.isNotEmpty() }?.let {
                out += "Earlier today cfg mentioned: " + it.joinToString("; ") + ". Bring one up only if it fits."
            }
        }
        Playbook.sectionFor(latest)?.let { out += it }
        return out
    }

    private fun noteSmallTalk(text: String, now: Long) {
        val t = text.trim()
        val today = Instant.ofEpochMilli(now).atZone(zone).toLocalDate().toString()
        synchronized(mentioned) {
            if (today != day) {
                day = today
                mentioned.clear()
            }
            if (SMALL_TALK.containsMatchIn(t.lowercase()) && t.length <= 120 && t !in mentioned) mentioned += t.trimEnd('.', '!')
        }
    }

    private companion object {
        val SMALL_TALK = Regex("""^(i'?m|i am|i feel|i'?ve got|i have|i got|i just|today i|tonight i|i'?ll be)\b(?!.*\?$)""")
    }
}
