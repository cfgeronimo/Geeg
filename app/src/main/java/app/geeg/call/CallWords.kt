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
