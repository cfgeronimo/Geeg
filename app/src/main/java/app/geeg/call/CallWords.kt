package app.geeg.call

/** Lower-case words of a spoken line, letters and digits only, for comparing what was heard. */
object CallWords {
    private val word = Regex("[\\p{L}\\p{N}']+")

    fun of(text: String): List<String> = word.findAll(text.lowercase()).map { it.value.trim('\'') }
        .filter { it.isNotEmpty() }.toList()

    /** How the recognisers mishear "Geeg" (laptop test, Dec 15: "Jig", "Jeeg", "P J"). */
    private val name = Regex(
        "\\b(jeeg|jig|jigg|jeek|geek|gig|gieg|g ?g|p ?j|gee g|ji g)\\b(?=[\\s,.!?]|$)",
        RegexOption.IGNORE_CASE,
    )
    private val greeting = Regex("^\\s*(hey|hi|ok|okay|yo)[ ,]+", RegexOption.IGNORE_CASE)

    /** Two to six single letters in a row, as a recogniser writes spelled letters: "P. S. T.", "p s t". */
    private val spelled = Regex("(?<![\\p{L}'])(?:[A-Za-z]\\.?[ ,]+){1,5}[A-Za-z]\\.?(?![\\p{L}'])")

    /** cfg's words that the recognisers get wrong (calls on Dec 15), with what was meant. */
    private val fixes = listOf(
        Regex("\\bpok[eé]mon(?:s)? (?:go|goal|gold|bill|code|ko|geo)\\b", RegexOption.IGNORE_CASE) to "Pokémon GO",
        Regex("\\bpok[eé]mon\\b", RegexOption.IGNORE_CASE) to "Pokémon",
        Regex("\\bspot ?a ?fy\\b|\\bspotted fly\\b", RegexOption.IGNORE_CASE) to "Spotify",
        Regex("\\bjelly ?fin\\b", RegexOption.IGNORE_CASE) to "Jellyfin",
        // The first word of a line is sometimes cut off before the recogniser hears it (health check, Dec 16).
        Regex("^\\s*time is it\\b", RegexOption.IGNORE_CASE) to "What time is it",
        Regex("^\\s*(?:the )?weather (?:like )?(today|tomorrow|tonight)\\b", RegexOption.IGNORE_CASE) to "What's the weather \$1",
    )

    /**
     * Cleans up a heard line: spelled letters become one word ("T. s. t." → "TST", so a time zone
     * or a code survives), and words cfg uses that the recogniser mishears are put right.
     */
    fun tidy(text: String): String {
        var out = spelled.replace(text) { m ->
            val letters = m.value.filter { it.isLetter() }
            // "I a" or "a I" is speech, not spelling; spelling is shown in capitals.
            if (letters.length < 2 || letters.equals("ia", ignoreCase = true) || letters.equals("ai", ignoreCase = true)) {
                m.value
            } else {
                letters.uppercase() + if (m.value.trimEnd().endsWith('.') && m.range.last == text.lastIndex) "." else ""
            }
        }
        for ((wrong, right) in fixes) out = wrong.replace(out, right)
        return out
    }

    /** Puts cfg's assistant's name back when it opens a request ("Hey Jig, play…" → "Hey Geeg, play…"). */
    fun fixName(text: String): String {
        val head = greeting.find(text)?.value ?: ""
        val rest = text.substring(head.length)
        val match = name.find(rest) ?: return text
        if (match.range.first != 0) return text
        // Without "hey" in front, only a name said on its own ("Jig, …") counts.
        if (head.isEmpty() && rest.getOrNull(match.range.last + 1)?.let { it in ",.!?" } != true) return text
        return head + "Geeg" + rest.substring(match.range.last + 1)
    }
}
