package app.geeg.assist

/**
 * Splits a written answer into what is said aloud and what stays on screen. Speech gets the first
 * few plain sentences (no markdown, links, code or citation marks); the screen keeps the full text
 * and the list of sources. Voice-design guides agree: answer first, keep it short, let cfg ask more.
 */
object SpokenReply {

    data class Reply(val spoken: String, val screen: String, val sources: List<String>, val trimmed: Boolean)

    const val DEFAULT_MAX_SENTENCES = 2
    const val DEFAULT_MAX_CHARS = 300

    private val url = Regex("""https?://[^\s)\]>]+""")
    private val mdLink = Regex("""\[([^\]]+)]\((https?://[^)\s]+)\)""")
    private val codeBlock = Regex("""```.*?```""", RegexOption.DOT_MATCHES_ALL)
    private val citation = Regex("""\[(\d+(,\s*\d+)*)]""")
    private val markup = Regex("""(\*\*|__|\*|`|^#{1,6}\s*|^>\s*|^\s*[-*•]\s+|^\s*\d+\.\s+)""", RegexOption.MULTILINE)
    private val sentenceEnd = Regex("""(?<=[.!?])\s+(?=[A-Z0-9"'])""")

    fun shape(
        answer: String,
        maxSentences: Int = DEFAULT_MAX_SENTENCES,
        maxChars: Int = DEFAULT_MAX_CHARS,
    ): Reply {
        val sources = (mdLink.findAll(answer).map { it.groupValues[2] } + url.findAll(answer).map { it.value })
            .map { it.trimEnd('.', ',', ';') }.distinct().toList()
        val plain = answer
            .replace(codeBlock, " ")
            .replace(mdLink, "$1")
            .replace(url, "")
            .replace(citation, "")
            .replace(markup, "")
            .replace(Regex("""\(\s*\)"""), "")
            .replace(Regex("""\s+"""), " ")
            .replace(Regex("""\s+([.,!?;:])"""), "$1")
            .trim()
        val sentences = plain.split(sentenceEnd).filter { it.isNotBlank() }
        var spoken = sentences.take(maxSentences.coerceAtLeast(1)).joinToString(" ")
        if (spoken.length > maxChars) {
            val cut = spoken.lastIndexOf(' ', maxChars).takeIf { it > 0 } ?: maxChars
            spoken = spoken.substring(0, cut).trimEnd(',', ';', ':') + "…"
        }
        val trimmed = spoken.length < plain.length
        return Reply(spoken = spoken, screen = answer.trim(), sources = sources, trimmed = trimmed)
    }
}
