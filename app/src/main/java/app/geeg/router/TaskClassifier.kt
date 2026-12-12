package app.geeg.router

import app.geeg.providers.ChatMessage

/** Picks a [TaskKind] from the text alone. Runs on the phone; nothing is sent anywhere. */
object TaskClassifier {

    /** A latest message longer than this is bulk reading whatever it says. */
    const val VERY_LONG_CHARS = 6_000

    /** A paste of at least this size next to a word like "summarise" is bulk reading. */
    const val LONG_PASTE_CHARS = 1_500

    private val readingWords = Regex(
        """\b(summari[sz]\w*|summary|tl;?dr|extract\w*|read (this|that|these|the following)|key points)\b""",
        RegexOption.IGNORE_CASE,
    )

    private val planningWritingCodeWords = Regex(
        """\b(plan|plans|planning|planned|roadmap|milestones?|timeline|project|""" +
            """draft\w*|write|writing|rewrite|rewriting|proofread\w*|edit|edits|editing|email|essay|""" +
            """code|coding|function|bug|bugs|debug\w*|refactor\w*|stack ?trace|exception|unit tests?)\b""",
        RegexOption.IGNORE_CASE,
    )

    private const val CODE_FENCE = "```"

    /** Looks at the latest user message, and at the size of the whole conversation. */
    fun classify(conversation: List<ChatMessage>): TaskKind {
        val latest = conversation.lastOrNull { it.role == ChatMessage.Role.USER }?.text.orEmpty()
        val totalChars = conversation.sumOf { it.text.length }
        return when {
            latest.length > VERY_LONG_CHARS -> TaskKind.BULK_READING
            readingWords.containsMatchIn(latest) &&
                (latest.length >= LONG_PASTE_CHARS || totalChars > VERY_LONG_CHARS) -> TaskKind.BULK_READING
            CODE_FENCE in latest || planningWritingCodeWords.containsMatchIn(latest) ->
                TaskKind.PLANNING_WRITING_CODE
            else -> TaskKind.QUICK_GENERATION
        }
    }
}
