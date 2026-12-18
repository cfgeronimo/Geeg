package app.geeg.agent

import app.geeg.mind.Secrets

/**
 * The phone's one screen for house rule 3: nothing personal goes to a free cloud model. The same
 * idea as the laptop's (laptop/swarm/screen.py): a secret, an email address, a phone number, a
 * street address, someone cfg knows by name, or his own life. Everything a free model would be
 * sent passes through here first ([FreeBrain]); what does not pass stays with the phone's model.
 */
class Private(
    /** People cfg knows: his contacts and the people in Geegee's memory. Read when asked, so new ones count. */
    private val names: () -> Set<String> = { emptySet() },
) {
    fun personal(text: String): Boolean = why(text) != null

    /** What makes [text] personal, in a few words, or null when it may leave the phone. */
    fun why(text: String): String? = when {
        Secrets.looksSecret(text) -> "a secret"
        EMAIL.containsMatchIn(text) -> "an email address"
        PHONE.containsMatchIn(text) -> "a phone number"
        ADDRESS.containsMatchIn(text) -> "a street address"
        OWN_LIFE.containsMatchIn(text) -> "something about your own life"
        namesSomeone(text) -> "someone you know"
        else -> null
    }

    private fun namesSomeone(text: String): Boolean {
        // "Dana's birthday" names Dana.
        val words = Said.norm(text.replace(Regex("""['’]s\b"""), ""))
        return names().any { name ->
            val whole = Said.norm(name)
            if (whole.length < MIN_NAME) return@any false
            if (has(words, whole)) return@any true
            // A first name alone counts too, unless it is also an everyday word ("Will", "May", "Mark").
            val first = whole.substringBefore(' ')
            first != whole && first.length >= MIN_NAME && first !in EVERYDAY && has(words, first)
        }
    }

    private fun has(words: String, name: String) = Regex("""(?:^| )${Regex.escape(name)}(?: |$)""").containsMatchIn(words)

    private companion object {
        const val MIN_NAME = 3
        val EMAIL = Regex("""[\w.+-]+@[\w-]+\.[\w.-]+""")
        val PHONE = Regex("""(?<![\d.])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?!\d)""")
        val ADDRESS = Regex(
            """\b\d{1,5} (?:[a-z]+ ){1,3}(?:street|st|avenue|ave|road|rd|boulevard|blvd|lane|ln|terrace)\b""",
            RegexOption.IGNORE_CASE,
        )
        val OWN_LIFE = Regex(
            """\bmy (?:wife|husband|girlfriend|boyfriend|partner|fianc[eé]e?|ex|mom|mum|mother|dad|father|son|daughter|kid|kids|child|children|""" +
                """brother|sister|family|boss|manager|coworker|landlord|doctor|therapist|dentist|lawyer|accountant|bank(?: account)?|salary|paycheck|""" +
                """rent|mortgage|debt|taxes|credit score|diagnosis|prescription|medication|meds|health|(?:home )?address|birthday)\b""" +
                """|\bi(?: am|'m| have been|'ve been)? feel(?:ing)?\b|\bi felt\b|\bwhere i live\b""",
            RegexOption.IGNORE_CASE,
        )
        val EVERYDAY = setOf(
            "will", "may", "mark", "bill", "grace", "rose", "art", "joy", "hope", "faith", "summer", "august", "april", "june", "sunny",
            "penny", "rich", "pat", "sue", "drew", "chase", "hunter", "mason", "carter", "parker", "reed", "lane", "dean", "grant", "frank",
            "miles", "chip", "dot", "gene", "guy", "herb", "iris", "ivy", "jade", "jean", "lily", "max", "olive", "pearl", "rob", "ruby",
            "sky", "star", "stone", "wade", "ward", "wren", "page", "bob", "jack", "nick", "angel", "christian", "crystal", "dawn", "eve",
        )
    }
}
