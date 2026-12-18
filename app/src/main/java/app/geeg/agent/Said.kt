package app.geeg.agent

/** Tidies what cfg said before the agent's rules read it. Pure. */
internal object Said {
    private val LEAD = Regex(
        """^(?:(?:hey|hi|ok|okay|yo|so|alright|all right|um+|uh+|now|and|well)[, ]+)*(?:(?:geegee|geeg|gigi|g g|gg)\b[,.! ]*)?(?:(?:please|can you|could you|would you|will you|can u|go ahead and|just|quickly)[, ]+)*""",
        RegexOption.IGNORE_CASE,
    )
    private val TAIL = Regex(
        """(?:[, ]+(?:please|pls|plz|for me|thanks|thank you|real quick|really quick|real fast|quickly|right now|now|again|for a sec|for a second|for a minute|geegee|geeg))*[\s.!?,]*$""",
        RegexOption.IGNORE_CASE,
    )
    private val SPACES = Regex("""\s+""")

    /** Without "hey Geegee", "can you", "please" and closing punctuation; the words keep their case. */
    fun tidy(said: String): String =
        said.trim().replace(LEAD, "").replace(TAIL, "").replace(SPACES, " ").trim().trim('"', '\'', '“', '”')

    /** [tidy], in lower case with nothing but letters, digits and single spaces. */
    fun plain(said: String): String = norm(tidy(said))

    /** Lower case, accents dropped, everything but letters and digits made a space. */
    fun norm(text: String): String =
        java.text.Normalizer.normalize(text, java.text.Normalizer.Form.NFD)
            .replace(Regex("""\p{M}+"""), "")
            .lowercase()
            .replace(Regex("""['’]"""), "")
            .replace(Regex("""[^a-z0-9]+"""), " ")
            .trim()
}
