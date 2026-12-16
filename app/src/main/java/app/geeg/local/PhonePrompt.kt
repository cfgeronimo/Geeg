package app.geeg.local

/**
 * Puts a phone-model prompt in an order its prompt cache can reuse. The engine keeps what it read
 * up to the newest message and reuses it next turn only if the new prompt starts with exactly
 * those tokens. The first system message is fixed, but the second one (the "keep in mind" lines)
 * changes every turn; in front of the history it made the phone re-read the whole conversation
 * before every answer. So the first system message stays on top and any further ones are put
 * inside the newest user message, after cfg's words, where only this turn reads them. (Ahead of
 * cfg's words, the phone model often began its answer with "Yes,".)
 */
object PhonePrompt {
    fun build(system: List<String>, history: List<Pair<String, String>>): List<Pair<String, String>> {
        val fixed = system.take(1).map { "system" to it }
        val changing = system.drop(1).filter { it.isNotBlank() }
        if (changing.isEmpty()) return fixed + history
        val last = history.lastOrNull()
        if (last == null || last.first != "user") return fixed + history + changing.map { "system" to it }
        return fixed + history.dropLast(1) + ("user" to (listOf(last.second) + changing).joinToString("\n\n"))
    }
}
