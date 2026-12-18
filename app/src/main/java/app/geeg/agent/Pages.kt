package app.geeg.agent

/** Turns what a page fetch gave into plain reading text. Pure, so it is tested. */
object Pages {
    private val READER_HEAD = Regex("""^(?:Title|URL Source|Published Time|Warning|Markdown Content):.*$""", RegexOption.MULTILINE)
    private val IMAGE = Regex("""!\[[^\]]*]\([^)]*\)""")
    private val LINK = Regex("""\[([^\]]*)]\((?:[^()]|\([^)]*\))*\)""")
    private val BLOCKS = Regex("""<(script|style|noscript|svg|head|nav|footer|form)\b.*?</\1>""", setOf(RegexOption.DOT_MATCHES_ALL, RegexOption.IGNORE_CASE))
    private val TAG = Regex("""<[^>]+>""")
    private val SPACE = Regex("""[ \t\u00A0]+""")
    private val BLANKS = Regex("""\n\s*\n\s*""")

    /** Jina's reader gives a few header lines and then the page as markdown: the words stay, the link targets and images go. */
    fun fromReader(text: String): String =
        tidy(text.replace(READER_HEAD, "").replace(IMAGE, "").replace(LINK, "$1"))

    /** A page's own HTML: scripts, styles and navigation dropped, then the tags. */
    fun fromHtml(html: String): String =
        tidy(app.geeg.tools.WebSearch.unescape(html.replace(BLOCKS, " ").replace(Regex("""<(?:br|/p|/div|/li|/h\d|/tr)\b[^>]*>""", RegexOption.IGNORE_CASE), "\n").replace(TAG, " ")))

    private fun tidy(text: String): String = text.replace(SPACE, " ").replace(BLANKS, "\n\n").lines().joinToString("\n") { it.trim() }.trim()
}
