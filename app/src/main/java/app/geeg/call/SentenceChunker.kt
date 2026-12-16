package app.geeg.call

/**
 * Cuts a model's streamed text into pieces that can be spoken while the rest is still being
 * written: at the end of a sentence or a line, or at a comma once the piece is long enough.
 * Markdown marks are dropped, since they are not meant to be read aloud.
 */
class SentenceChunker(
    private val minWordsBeforeComma: Int = 8,
    /** The first piece may be cut at a comma sooner, so Geeg starts talking quickly. */
    private val firstMinWords: Int = minWordsBeforeComma,
) {
    private val pending = StringBuilder()
    private var emitted = 0

    /** Adds streamed text and returns the pieces that are now complete. */
    fun add(text: String): List<String> {
        pending.append(text)
        val out = mutableListOf<String>()
        var start = 0
        var i = 0
        while (i < pending.length) {
            val c = pending[i]
            val next = pending.getOrNull(i + 1)
            val endsSentence = (c == '.' || c == '!' || c == '?') && next != null && next.isWhitespace() &&
                !(c == '.' && isAbbreviation(pending, start, i))
            val endsLine = c == '\n'
            val longClause = (c == ',' || c == ';' || c == ':') && next != null && next.isWhitespace() &&
                words(pending, start, i) >= (if (emitted == 0) firstMinWords else minWordsBeforeComma)
            if (endsSentence || endsLine || longClause) {
                clean(pending.substring(start, i + 1))?.let { out.add(it); emitted++ }
                start = i + 1
            }
            i++
        }
        pending.delete(0, start)
        return out
    }

    /** The rest, once the model has finished. */
    fun finish(): String? = clean(pending.toString()).also { pending.clear() }

    /** "Dr. Lee", "e.g. this", "J. Smith": the full stop at [dot] belongs to a short form, not the end of a sentence. */
    private fun isAbbreviation(text: CharSequence, from: Int, dot: Int): Boolean {
        var w = dot
        while (w > from && !text[w - 1].isWhitespace()) w--
        val word = text.subSequence(w, dot).toString().trimStart('(', '"', '\'').lowercase()
        return word in abbreviations || (word.length == 1 && word[0].isLetter() && word != "i" && word != "a")
    }

    private fun words(text: CharSequence, from: Int, to: Int): Int =
        text.subSequence(from, to).split(' ', '\n').count { it.isNotBlank() }

    private fun clean(piece: String): String? {
        val text = piece
            .replace(markdown, "")
            .replace(listMark, "")
            .replace(Regex("""\s+"""), " ")
            .trim()
        return text.takeIf { it.any(Char::isLetterOrDigit) }
    }

    private companion object {
        val abbreviations = setOf(
            "dr", "mr", "mrs", "ms", "prof", "st", "mt", "vs", "e.g", "i.e", "approx", "jr", "sr", "gen", "col", "sgt", "lt",
            "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "inc", "ltd", "co", "fig", "est",
        )
        val markdown = Regex("""[*_`#>]+""")
        val listMark = Regex("""^\s*(?:[-•]|\d+[.)])\s+""")
    }
}
