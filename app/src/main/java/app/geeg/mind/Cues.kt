package app.geeg.mind

import app.geeg.providers.ChatMessage
import java.time.Instant
import java.time.ZoneId

/**
 * Base know-how (MIND_SPEC M1) and conversation cues (M4), worked out by code each turn and given to
 * the model as a few short lines. Kept tiny: the N30 reads about 13 tokens a second.
 */
object Playbook {
    const val BASE = "Working through a task: know the goal, take the steps in order, check the result, then say what happened in one line."

    private val sections = listOf(
        Regex("""\b(calculate|how (much|many|long)|percent|total|average|divided|times|plus|minus|split)\b|\d+\s*[-+*/x]\s*\d+""") to
            "Numbers: list the numbers given, plan the steps, work them out one at a time, then check the result a second way.",
        Regex("""^(why|how (does|do|did|come|can))\b""") to
            "Why/how: first name the general principle behind it in one line, then apply it to this case.",
        Regex("""\b(research|look into|find out|what'?s the best|best way to)\b""") to
            "Research: split it into two or three smaller questions, answer each, compare, then give the answer with how sure you are and what's unknown.",
        Regex("""\b(plan|organi[sz]e|schedule|roadmap|steps? (for|to)|project)\b""") to
            "Planning: name the goal, list at most three next steps, say which one comes first and why.",
        Regex("""\b(broken|not working|doesn'?t work|error|crash(es|ed)?|fix|bug|stuck|won'?t (start|turn|load|connect))\b""") to
            "Fixing: ask or assume what changed last, try the simplest likely cause first, one step at a time, and say how to check it worked.",
        Regex("""\b(buy|price|cost|cheap(est)?|worth it|deal|budget|order)\b""") to
            "Buying: say the best pick for cfg's need first, one alternative, and what would change the choice. No invented prices.",
        Regex("""\b(write|draft|reply to|text|message|email|word(ing)?)\b""") to
            "Writing for cfg: match cfg's casual voice, keep it short, give the text ready to send; never send it without asking cfg first.",
        Regex("""\b(compare|vs\.?|versus|better|difference|pros and cons|which (one|is))\b""") to
            "Comparing: give the verdict first, then the one or two differences that matter. Say when you're unsure or facts may be out of date.",
    )

    /** The one section that fits [text], or null. */
    fun sectionFor(text: String): String? {
        val t = text.lowercase()
        return sections.firstOrNull { it.first.containsMatchIn(t) }?.second
    }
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
