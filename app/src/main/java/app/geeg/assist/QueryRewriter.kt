package app.geeg.assist

/**
 * Turns a spoken question into a short search query: drops the wake word and filler, and for a
 * short follow-up ("what about tomorrow?", "how old is he?") carries over the topic of the last
 * question, so cfg never has to repeat it. One query, one fetch.
 */
object QueryRewriter {

    private val leadingFiller = Regex(
        """^(hey |ok |okay )?(geeg[,.!]?\s*)?""" +
            """((can|could|would) you (please )?|please |tell me |i want to know |i'?d like to know |""" +
            """do you know |search (for |the web for )?|look up |google )*""",
        RegexOption.IGNORE_CASE,
    )
    private val trailing = Regex("""[\s?.!,]*(please|for me|thanks|thank you)?[\s?.!,]*$""", RegexOption.IGNORE_CASE)
    private val followUpStart = Regex("""^(and |but )?(what about|how about|and|what of)\b""", RegexOption.IGNORE_CASE)
    private val pronoun = Regex("""\b(it|its|he|she|they|them|his|her|their|that|there|this one)\b""", RegexOption.IGNORE_CASE)
    private val stopWords = setOf(
        "what", "whats", "what's", "is", "are", "the", "a", "an", "of", "in", "on", "for", "to", "how",
        "who", "when", "where", "why", "which", "does", "do", "did", "was", "were", "be", "about", "me",
        "and", "it", "this", "that", "with", "at", "by", "from", "will", "can", "you", "i",
    )

    /** Words a follow-up of this many words or fewer may borrow from the last question. */
    const val SHORT_FOLLOW_UP_WORDS = 6

    fun clean(spoken: String): String =
        spoken.trim().replace(leadingFiller, "").replace(trailing, "").replace(Regex("""\s+"""), " ").trim()

    /** [previous] is the last question asked, or null at the start of a conversation. */
    fun rewrite(spoken: String, previous: String?): String {
        val now = clean(spoken)
        if (previous.isNullOrBlank()) return now
        val words = now.split(' ').filter { it.isNotBlank() }
        val isFollowUp = words.size <= SHORT_FOLLOW_UP_WORDS &&
            (followUpStart.containsMatchIn(now) || pronoun.containsMatchIn(now))
        if (!isFollowUp) return now
        val topic = topicOf(clean(previous))
        if (topic.isEmpty()) return now
        val rest = now.replace(followUpStart, "").replace(pronoun, "").replace(Regex("""\s+"""), " ").trim()
        return "$topic $rest".trim()
    }

    private fun topicOf(question: String): String =
        question.split(Regex("""\s+"""))
            .map { it.trim('?', '.', ',', '!', '\'', '"') }
            .filter { it.isNotEmpty() && it.lowercase() !in stopWords }
            .joinToString(" ")
}
