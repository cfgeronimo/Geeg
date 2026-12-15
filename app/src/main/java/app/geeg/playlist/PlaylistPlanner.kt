package app.geeg.playlist

/**
 * Turns the model's song ideas into a playlist that fits cfg: drops banned and recently skipped
 * songs and repeats, keeps any one artist from taking over, mixes favourites with new finds, and
 * picks the right Spotify search result for each song. The model suggests; this decides.
 */
class PlaylistPlanner(private val taste: TasteProfile) {

    data class Idea(val title: String, val artist: String)

    /** One search result from Spotify (title, artists, uri, and whether it is a cover/karaoke etc.). */
    data class Found(val title: String, val artist: String, val uri: String, val popularity: Int = 0)

    data class Plan(val picks: List<Idea>, val dropped: Map<Idea, String>)

    fun plan(
        ideas: List<Idea>,
        size: Int = 25,
        maxPerArtist: Int = 3,
        /** Share of songs from artists cfg has not played much: new finds. */
        newShare: Double = 0.3,
        /** For a queue: also drop songs cfg has just heard. */
        skipRecentlyPlayed: Boolean = false,
    ): Plan {
        val dropped = LinkedHashMap<Idea, String>()
        val seen = HashSet<String>()
        val perArtist = HashMap<String, Int>()
        val ok = ArrayList<Idea>()
        for (idea in ideas) {
            val key = TasteProfile.trackKey(idea.title, idea.artist)
            val artist = TasteProfile.norm(idea.artist)
            when {
                idea.title.isBlank() || idea.artist.isBlank() -> dropped[idea] = "incomplete"
                !seen.add(key) -> dropped[idea] = "duplicate"
                taste.isBanned(idea.title, idea.artist) -> dropped[idea] = "banned"
                taste.recentlySkipped(idea.title, idea.artist) -> dropped[idea] = "skipped recently"
                skipRecentlyPlayed && taste.recentlyPlayed(idea.title, idea.artist) -> dropped[idea] = "just heard"
                (perArtist[artist] ?: 0) >= maxPerArtist -> dropped[idea] = "too many by this artist"
                else -> {
                    perArtist[artist] = (perArtist[artist] ?: 0) + 1
                    ok += idea
                }
            }
        }
        val (known, fresh) = ok.partition { taste.artistScore(it.artist) >= KNOWN_LINE }
        val freshCount = (size * newShare).toInt().coerceAtMost(fresh.size)
        val knownSorted = known.sortedByDescending { taste.artistScore(it.artist) + taste.trackScore(it.title, it.artist) }
        val picks = interleave(knownSorted.take(size - freshCount), fresh.take(freshCount))
        val fill = (knownSorted.drop(size - freshCount) + fresh.drop(freshCount)).take(size - picks.size)
        return Plan(picks + fill, dropped)
    }

    /** Best match for an idea among search results, or null when none is really that song. */
    fun bestMatch(idea: Idea, results: List<Found>): Found? =
        results.filter { r ->
            val title = TasteProfile.norm(r.title)
            artistMatches(idea.artist, r.artist) && title.startsWith(TasteProfile.norm(idea.title)) &&
                junk.none { it in title && it !in TasteProfile.norm(idea.title) }
        }.maxByOrNull { (if (TasteProfile.norm(it.title) == TasteProfile.norm(idea.title)) 1000 else 0) + it.popularity }

    private fun artistMatches(wanted: String, got: String): Boolean {
        val w = TasteProfile.norm(wanted)
        val g = TasteProfile.norm(got)
        return g.contains(w) || w.contains(g)
    }

    private fun <T> interleave(a: List<T>, b: List<T>): List<T> {
        if (b.isEmpty()) return a
        val out = ArrayList<T>(a.size + b.size)
        val every = (a.size / (b.size + 1)).coerceAtLeast(1)
        var bi = 0
        a.forEachIndexed { i, x ->
            out += x
            if ((i + 1) % every == 0 && bi < b.size) out += b[bi++]
        }
        while (bi < b.size) out += b[bi++]
        return out
    }

    companion object {
        const val KNOWN_LINE = 1.0
        private val junk = listOf("karaoke", "instrumental", "cover", "tribute", "8 bit", "lullaby", "remix", "live", "sped up", "slowed")
    }
}
