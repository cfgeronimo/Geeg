package app.geeg.playlist

/**
 * Reads a spoken music request into what to do:
 * - "queue up some chill R&B" → [Mode.QUEUE], 10 songs added to the current Spotify queue;
 * - "make me a playlist of 90s hip hop called Gym" → [Mode.PLAYLIST], 25 songs, named "Gym";
 * - "queue 5 songs like Redbone" → 5 songs, vibe "like Redbone".
 * "play X" stays the existing spotify.play command and is not handled here.
 */
data class MusicRequest(val mode: Mode, val vibe: String, val count: Int, val name: String? = null) {

    enum class Mode { QUEUE, PLAYLIST }

    companion object {
        const val QUEUE_DEFAULT = 10
        const val PLAYLIST_DEFAULT = 25
        const val MAX_SONGS = 100

        private val queue = Regex("""^(?:hey geeg,?\s*)?(?:can you\s+|please\s+)?(?:queue|line)\s*(?:up)?\s+(.*)$""", RegexOption.IGNORE_CASE)
        private val playlist = Regex("""^(?:hey geeg,?\s*)?(?:can you\s+|please\s+)?(?:make|create|build)\s+(?:me\s+)?(?:a\s+)?playlist\s*(.*)$""", RegexOption.IGNORE_CASE)
        private val called = Regex("""\s+(?:called|named)\s+(.+)$""", RegexOption.IGNORE_CASE)
        private val number = Regex("""^(\d{1,3})\s+""")
        private val words = mapOf("a few" to 5, "a couple" to 3, "a couple of" to 3, "some" to 0, "a bunch of" to 15, "an hour of" to 15)
        private val filler = Regex("""^(?:of\s+|with\s+|for\s+|some\s+|more\s+|songs?\s+|tracks?\s+|music\s+)+|\s+(?:songs?|tracks?|music)(?=\s|$)|\s*(?:for me|please)[.!?]*$""", RegexOption.IGNORE_CASE)

        fun parse(spoken: String): MusicRequest? {
            val text = spoken.trim().trimEnd('.', '!', '?')
            val (mode, rest0) = queue.matchEntire(text)?.let { Mode.QUEUE to it.groupValues[1] }
                ?: playlist.matchEntire(text)?.let { Mode.PLAYLIST to it.groupValues[1] }
                ?: return null
            var rest = rest0.trim()
            var name: String? = null
            if (mode == Mode.PLAYLIST) called.find(rest)?.let { name = it.groupValues[1].trim(); rest = rest.removeRange(it.range) }
            var count = if (mode == Mode.QUEUE) QUEUE_DEFAULT else PLAYLIST_DEFAULT
            number.find(rest)?.let { count = it.groupValues[1].toInt(); rest = rest.removeRange(it.range) }
            for ((w, n) in words.entries.sortedByDescending { it.key.length }) {
                if (rest.lowercase().startsWith("$w ")) { if (n > 0) count = n; rest = rest.substring(w.length).trim(); break }
            }
            var vibe = rest
            repeat(3) { vibe = vibe.replace(filler, " ").replace(Regex("""\s+"""), " ").trim() }
            if (vibe.isEmpty() || vibe.equals("these", true)) vibe = "my usual"
            return MusicRequest(mode, vibe, count.coerceIn(1, MAX_SONGS), name)
        }
    }
}
