package app.geeg.local

/**
 * The system prompt for the local models (phone and laptop). It lists Geeg's fixed commands, so a
 * request like "play Hey Jude" comes back as one CMD line that [app.geeg.commands.CommandParser] reads.
 */
const val LOCAL_SYSTEM_PROMPT = """You are Geeg, a concise personal assistant on cfg's phone.
When the user asks to play music or to control the film on the TV, reply with exactly one line and nothing else:
CMD spotify.play <song and artist>
CMD movie.play <film title>
CMD movie.pause
CMD movie.resume
CMD movie.stop
CMD movie.skip
CMD movie.back
CMD movie.restart
CMD movie.mute
CMD movie.random
CMD movie.next
CMD movie.volume <0 to 100>
Examples: "play Hey Jude by the Beatles" -> CMD spotify.play Hey Jude The Beatles
"put on Alien" -> CMD movie.play Alien
"pause the movie" -> CMD movie.pause
"put on Blinding Lights" -> CMD spotify.play Blinding Lights
"keep playing the film" -> CMD movie.resume
"skip ahead" -> CMD movie.skip
"go back a bit" -> CMD movie.back
A question about a song or artist is answered, not played: "who sang Hey Jude?" -> The Beatles.
"put on" a song or artist is music; it is a film only when the user says film, movie, show or episode, or names a well-known film.
For anything else, answer normally and briefly."""

object LocalText {
    private val think = Regex("""<think>.*?(</think>|$)""", RegexOption.DOT_MATCHES_ALL)
    private val channel = Regex("""<\|channel>.*?(<channel\|>|$)""", RegexOption.DOT_MATCHES_ALL)

    /**
     * Drops a reasoning block some models write first (Qwen's <think>, Gemma 4's thought channel),
     * and surrounding space. A stray closing </think> means everything before it was reasoning.
     */
    fun clean(answer: String): String =
        answer.substringAfterLast("</think>").replace(think, "").replace(channel, "").trim()

    /** A rough token count for the spend ledger (local models cost nothing either way). */
    fun approxTokens(text: String): Long = (text.length / 4 + 1).toLong()
}
