package app.geeg.playlist

import kotlin.math.exp
import kotlin.math.ln

/**
 * cfg's music taste, learned on the phone. Starts from Spotify Liked Songs and top artists (seed),
 * then keeps learning from what is played to the end, skipped, or asked for by name. Scores fade
 * with a half-life so taste can change. Nothing here talks to Spotify.
 */
class TasteProfile(
    private val now: () -> Long = System::currentTimeMillis,
    private val halfLifeMillis: Long = 60L * DAY,
) {
    enum class Signal(val weight: Double) {
        LIKED(3.0),       // in Liked Songs (seed)
        TOP_ARTIST(4.0),  // in Spotify's top artists (seed)
        ASKED(2.0),       // cfg asked for it by name
        PLAYED(1.0),      // played to the end
        SKIPPED(-1.5),    // skipped in the first 30 s
        BANNED(-100.0),   // "never play this again"
    }

    private data class Score(var value: Double, var at: Long)

    private val artists = HashMap<String, Score>()
    private val tracks = HashMap<String, Score>()
    private val recentSkips = ArrayDeque<String>()
    private val recentPlays = ArrayDeque<String>()

    fun record(signal: Signal, artist: String, track: String? = null) {
        bump(artists, norm(artist), signal.weight)
        if (track != null) {
            bump(tracks, trackKey(track, artist), signal.weight)
            if (signal == Signal.PLAYED || signal == Signal.ASKED) {
                recentPlays.addLast(trackKey(track, artist))
                while (recentPlays.size > RECENT_PLAYS) recentPlays.removeFirst()
            }
            if (signal == Signal.SKIPPED) {
                recentSkips.addLast(trackKey(track, artist))
                while (recentSkips.size > RECENT_SKIPS) recentSkips.removeFirst()
            }
        }
    }

    fun artistScore(artist: String): Double = current(artists[norm(artist)])
    fun trackScore(track: String, artist: String): Double = current(tracks[trackKey(track, artist)])
    /** Heard in the last [RECENT_PLAYS] songs, so a queue does not repeat it. */
    fun recentlyPlayed(track: String, artist: String) = trackKey(track, artist) in recentPlays
    fun recentlySkipped(track: String, artist: String) = trackKey(track, artist) in recentSkips
    fun isBanned(track: String, artist: String) =
        trackScore(track, artist) <= BAN_LINE || artistScore(artist) <= BAN_LINE

    /** The artists to describe cfg's taste to the model, best first. */
    fun topArtists(n: Int = 15): List<String> =
        artists.entries.map { it.key to current(it.value) }.filter { it.second > 0 }
            .sortedByDescending { it.second }.take(n).map { it.first }

    private fun bump(map: HashMap<String, Score>, key: String, w: Double) {
        val s = map.getOrPut(key) { Score(0.0, now()) }
        s.value = current(s) + w
        s.at = now()
    }

    private fun current(s: Score?): Double {
        s ?: return 0.0
        if (s.value <= BAN_LINE) return s.value // bans never fade
        val age = (now() - s.at).coerceAtLeast(0)
        return s.value * exp(-ln(2.0) * age / halfLifeMillis)
    }

    companion object {
        const val DAY = 24L * 60 * 60 * 1000
        const val RECENT_SKIPS = 50
        const val RECENT_PLAYS = 100
        const val BAN_LINE = -50.0
        fun norm(s: String) = s.lowercase().replace(Regex("""[^a-z0-9 ]"""), "").replace(Regex("""\s+"""), " ").trim()
        fun trackKey(track: String, artist: String) = norm(track) + " — " + norm(artist)
    }
}
