package app.geeg.agent

import app.geeg.tools.InstalledApp

/** What cfg asked to hear: [query] null = just music; [player] = the app he named for it, in lower case. */
data class MusicAsk(val query: String?, val player: String?) {
    companion object {
        private const val VERB =
            """(?:play|put on|throw on|queue up|start playing|listen to|i (?:(?:want|need|would like|'d like|’d like) to|wanna) (?:hear|listen to)|let'?s (?:hear|listen to|play))(?: me)?"""
        private const val PLAYERS =
            """spotify|metrolist|youtube music|yt music|auxio|apple music|amazon music|tidal|soundcloud|deezer|pandora|poweramp|vlc|(?:the |my )?music(?: app| player)?"""
        private val JUST = Regex("""^$VERB (?:some |my |the |any |a little |a bit of )?(?:music|tunes|songs|jams)(?: (?:on|in|with|using|from) ($PLAYERS))?$""", RegexOption.IGNORE_CASE)
        private val ON_PLAYER = Regex("""^$VERB (.+?) (?:on|in|with|using|from) ($PLAYERS)$""", RegexOption.IGNORE_CASE)
        private val PLAY = Regex("""^$VERB (.+)$""", RegexOption.IGNORE_CASE)

        // Two steps in one breath: "open music and play kanye west" (cfg on the N30, Dec 18).
        private const val OPEN = """(?:open|launch|start|pull up|bring up|go (?:to|on)|use)(?: up)?"""
        private val OPEN_AND_PLAY = Regex("""^$OPEN ($PLAYERS) and (?:then )?(?:play|put on|queue up|search(?: for)?|look up|find)(?: me)? (.+)$""", RegexOption.IGNORE_CASE)
        private val OPEN_AND_JUST_PLAY = Regex(
            """^$OPEN ($PLAYERS) and (?:then )?(?:just )?play(?: (?:something|anything|some music|music|some tunes))?$""",
            RegexOption.IGNORE_CASE,
        )

        /** A film, a show or a video: the media server's or YouTube's, never the music app's. */
        private val VIDEO = Regex(
            """^(?:a |an |the |some |my |that |this )?(?:random |next |new |latest |last )?(?:movie|film|show|episode|tv show|series|video|videos|trailer)\b|\bon (?:the )?(?:tv|apple tv|jellyfin|moonfin)$""",
            RegexOption.IGNORE_CASE,
        )
        private val YOUTUBE = Regex("""\b(?:on|in|from) youtube$|^youtube\b""", RegexOption.IGNORE_CASE)

        /** Null when [said] does not ask for music. */
        fun parse(said: String): MusicAsk? {
            val text = Said.tidy(said)
            if (YOUTUBE.containsMatchIn(text)) return null
            JUST.matchEntire(text)?.let { return MusicAsk(null, player(it.groupValues[1])) }
            OPEN_AND_JUST_PLAY.matchEntire(text)?.let { return MusicAsk(null, player(it.groupValues[1])) }
            val opened = OPEN_AND_PLAY.matchEntire(text)
            val named = if (opened == null) ON_PLAYER.matchEntire(text) else null
            val query = (opened?.groupValues?.get(2) ?: named?.groupValues?.get(1) ?: PLAY.matchEntire(text)?.groupValues?.get(1))
                ?.trim()?.trim('"', '\'', '“', '”') ?: return null
            if (query.isEmpty() || VIDEO.containsMatchIn(query)) return null
            return MusicAsk(query, (opened?.groupValues?.get(1) ?: named?.groupValues?.get(2))?.let(::player))
        }

        /** "the music app" and "music" are the app he already uses, so no player is named. */
        private fun player(word: String): String? =
            word.lowercase().trim().takeIf { it.isNotEmpty() && !Regex("""^(?:the |my )?music(?: app| player)?$""").matches(it) }
    }
}

/**
 * Which app plays music. cfg (Dec 18): "there is an app called music that I use… I no longer use
 * Spotify." The app he chose by name once is kept; before that an app simply called Music, then the
 * music apps known here in order, then any other player, and Spotify and plain YouTube last.
 */
object MusicPick {
    private val FIRST = listOf("com.metrolist.music", "com.google.android.apps.youtube.music", "org.oxycblt.auxio")
    private val LAST = listOf("com.spotify.music", "com.google.android.youtube")
    private val ALIASES = mapOf(
        "youtube music" to "com.google.android.apps.youtube.music",
        "yt music" to "com.google.android.apps.youtube.music",
        "spotify" to "com.spotify.music",
        "metrolist" to "com.metrolist.music",
        "auxio" to "org.oxycblt.auxio",
    )

    /** [players] are the installed apps that can be asked to play something; [chosen] is a package name. */
    fun pick(players: List<InstalledApp>, chosen: String?): InstalledApp? =
        players.firstOrNull { it.packageName == chosen }
            ?: players.firstOrNull { it.label.trim().equals("music", ignoreCase = true) }
            ?: FIRST.firstNotNullOfOrNull { p -> players.firstOrNull { it.packageName == p } }
            ?: players.firstOrNull { it.packageName !in LAST }
            ?: LAST.firstNotNullOfOrNull { p -> players.firstOrNull { it.packageName == p } }

    /** The player cfg named ("spotify", "youtube music"), or null when it is not installed. */
    fun named(word: String, players: List<InstalledApp>): InstalledApp? {
        val w = Said.norm(word)
        ALIASES[w]?.let { pkg -> players.firstOrNull { it.packageName == pkg }?.let { return it } }
        return players.firstOrNull { Said.norm(it.label) == w }
    }
}
