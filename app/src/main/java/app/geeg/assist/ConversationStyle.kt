package app.geeg.assist

/**
 * Small conversational habits, kept out of the model so they work the same on every model:
 * - calls cfg by one of their names, now and then, never every turn;
 * - matches their length: a few words asked gets a short reply, a long message may get more;
 * - asks at most one clarifying question in a row, then makes its best guess and says so;
 * - adds a line to the system prompt describing all of this.
 */
class ConversationStyle(
    private val names: List<String> = DEFAULT_NAMES,
    /** Use a name about once every this many replies. */
    private val nameEvery: Int = 4,
) {
    private var replies = 0
    private var clarifiedLastTurn = false

    /** Sentences to speak for a message of this length. */
    fun sentencesFor(userMessage: String): Int {
        val words = userMessage.trim().split(Regex("""\s+""")).count { it.isNotBlank() }
        return when {
            words <= 6 -> 1
            words <= 25 -> 2
            else -> 3
        }
    }

    /** The name to open this reply with, or null. Rotates through [names]. */
    fun nameForNextReply(): String? {
        val n = replies++
        if (names.isEmpty() || n % nameEvery != 0) return null
        return names[(n / nameEvery) % names.size]
    }

    /**
     * True if Geeg may ask a clarifying question now. After one question, the next turn must
     * answer (best guess), so cfg is never stuck in a loop of questions.
     */
    fun mayClarify(): Boolean = !clarifiedLastTurn

    /** Call once per Geeg turn with whether that turn was a clarifying question. */
    fun recordTurn(askedToClarify: Boolean) {
        clarifiedLastTurn = askedToClarify
    }

    fun systemPromptLine(): String =
        "The user goes by ${names.joinToString(", ")} (lowercase). Answer first, in plain spoken words, " +
            "matching their length and tone. If a request is unclear, ask one short question at most; " +
            "if you already asked, make your best guess and say it is a guess. Use what was just said " +
            "for follow-ups instead of asking them to repeat."

    companion object {
        val DEFAULT_NAMES = listOf("cfg", "los", "boss")
    }
}
