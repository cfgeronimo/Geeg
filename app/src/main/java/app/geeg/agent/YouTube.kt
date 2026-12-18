package app.geeg.agent

import kotlin.math.log10
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** One search result. [seconds] is null for a live stream; [views] null when the page does not say. */
data class YouTubeVideo(
    val id: String,
    val title: String,
    val channel: String,
    val views: Long?,
    val seconds: Int?,
    val age: String?,
    val verified: Boolean,
)

/**
 * YouTube's own search page, read without a key: its results are in a JSON block
 * ("ytInitialData") in the page. Every "videoRenderer" in it is one video, wherever the page
 * layout puts it.
 */
object YouTubeResults {
    fun url(query: String): String = "https://www.youtube.com/results?hl=en&search_query=" + java.net.URLEncoder.encode(query, "UTF-8")

    /** Sent with the request: a desktop browser's name, and the cookie that skips the consent page. */
    val HEADERS = mapOf(
        "User-Agent" to "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language" to "en-US,en;q=0.9",
        "Cookie" to "SOCS=CAI; CONSENT=YES+1",
    )

    private val DATA = Regex("""ytInitialData\s*=\s*(\{.*?\});\s*</script>""", RegexOption.DOT_MATCHES_ALL)

    fun parse(html: String): List<YouTubeVideo> {
        val json = DATA.find(html)?.groupValues?.get(1) ?: return emptyList()
        val root = runCatching { Json.parseToJsonElement(json) }.getOrNull() ?: return emptyList()
        val out = ArrayList<YouTubeVideo>()
        fun walk(e: JsonElement) {
            when (e) {
                is JsonObject -> {
                    (e["videoRenderer"] as? JsonObject)?.let { video(it)?.let(out::add) }
                    e.values.forEach(::walk)
                }
                is JsonArray -> e.forEach(::walk)
                else -> Unit
            }
        }
        walk(root)
        return out.distinctBy { it.id }
    }

    private fun video(v: JsonObject): YouTubeVideo? {
        val id = (v["videoId"] as? JsonPrimitive)?.content?.takeIf { ID.matches(it) } ?: return null
        val title = text(v["title"]) ?: return null
        return YouTubeVideo(
            id = id,
            title = title,
            channel = text(v["ownerText"]) ?: text(v["longBylineText"]) ?: "",
            views = text(v["viewCountText"])?.let(::views),
            seconds = text(v["lengthText"])?.let(::seconds),
            age = text(v["publishedTimeText"]),
            verified = (v["ownerBadges"] as? JsonArray)?.toString()?.contains("VERIFIED") == true,
        )
    }

    /** YouTube writes text either as {"simpleText": …} or as {"runs": [{"text": …}, …]}. */
    private fun text(e: JsonElement?): String? {
        val o = e as? JsonObject ?: return null
        (o["simpleText"] as? JsonPrimitive)?.content?.let { return it }
        return (o["runs"] as? JsonArray)?.joinToString("") { ((it as? JsonObject)?.get("text") as? JsonPrimitive)?.content.orEmpty() }?.takeIf { it.isNotBlank() }
    }

    /** "15,279,731 views", "1.2M views". Null for "312 watching" (a live stream) and for no number. */
    internal fun views(text: String): Long? {
        if (!text.contains("view", ignoreCase = true)) return null
        val m = Regex("""([\d.,]+)\s*([KMB])?""", RegexOption.IGNORE_CASE).find(text) ?: return null
        val scale = when (m.groupValues[2].uppercase()) { "K" -> 1_000.0; "M" -> 1_000_000.0; "B" -> 1_000_000_000.0; else -> 1.0 }
        val number = if (scale == 1.0) m.groupValues[1].replace(",", "").replace(".", "") else m.groupValues[1].replace(",", "")
        return number.toDoubleOrNull()?.let { (it * scale).toLong() }
    }

    /** "1:18" is 78, "1:02:03" is 3723. */
    internal fun seconds(text: String): Int? {
        val parts = text.trim().split(':').map { it.toIntOrNull() ?: return null }
        if (parts.isEmpty() || parts.size > 3) return null
        return parts.fold(0) { total, p -> total * 60 + p }
    }

    private val ID = Regex("""[A-Za-z0-9_-]{6,20}""")
}

/**
 * "Find the best one for me": among the results, a real video (not a Short, not a live stream
 * unless one was asked for) whose title is about what was asked, the better watched the better,
 * and in YouTube's own order when little else tells them apart.
 */
object YouTubePick {
    private val FILLER = setOf(
        "how", "to", "a", "an", "the", "of", "on", "in", "for", "and", "video", "videos", "youtube", "me", "that", "this",
        "with", "is", "my", "about", "some", "best", "new", "latest", "one",
    )
    private const val SHORT_SECONDS = 60

    fun best(query: String, videos: List<YouTubeVideo>): YouTubeVideo? {
        if (videos.isEmpty()) return null
        val q = Said.norm(query)
        val wantsLive = Regex("""\b(live|stream|streaming|radio)\b""").containsMatchIn(q)
        val wantsShort = Regex("""\bshorts?\b""").containsMatchIn(q)
        val fit = videos.withIndex().filter { (_, v) ->
            (wantsLive || v.seconds != null) && (wantsShort || v.seconds == null || v.seconds >= SHORT_SECONDS)
        }
        if (fit.isEmpty()) return videos.first()
        val words = q.split(' ').filter { it.isNotEmpty() && it !in FILLER }.map(::stem)
        return fit.maxByOrNull { (index, v) -> score(v, index, words) }?.value
    }

    private fun score(v: YouTubeVideo, index: Int, words: List<String>): Double {
        val said = (Said.norm(v.title) + " " + Said.norm(v.channel)).split(' ').map(::stem).toSet()
        val onTopic = if (words.isEmpty()) 1.0 else words.count { it in said }.toDouble() / words.size
        val watched = (log10((v.views ?: 0L) + 1.0).coerceAtMost(8.0)) / 8.0
        return onTopic * 3.0 + watched * 1.5 + (if (v.verified) 0.4 else 0.0) - index * 0.08
    }

    /** "knots" and "knot" are the same word here. */
    private fun stem(word: String): String = if (word.length > 3 && word.endsWith("s")) word.dropLast(1) else word
}

/** Hears a YouTube video being asked for; gives what to search for, or null. */
object YouTubeAsk {
    private val ON_YOUTUBE = Regex(
        """^(?:look up|search(?: for)?|find|play|put on|pull up|watch|show me|get|open|i (?:(?:want|would like|'d like|’d like) to|wanna) (?:watch|see)|let'?s watch)(?: me)? (.+?) (?:on|in|from) youtube$""",
        RegexOption.IGNORE_CASE,
    )
    private val OPEN_AND = Regex(
        """^(?:open|launch|start|pull up|bring up|go (?:to|on)|get on|hop on|use)(?: up)? (?:youtube|yt)(?: app)? and (?:then )?(?:play|put on|search(?: for)?|look up|find|watch|show me|pull up)(?: me)? (.+)$""",
        RegexOption.IGNORE_CASE,
    )
    private val SEARCH_YOUTUBE = Regex("""^(?:search|look)(?: on| in| up on)? youtube for (.+)$""", RegexOption.IGNORE_CASE)
    private val YOUTUBE_FIRST = Regex("""^youtube (?:search )?(?:for )?(?!(?:music|tv|kids|studio)$)(.+)$""", RegexOption.IGNORE_CASE)
    private val A_VIDEO = Regex(
        """^(?:(?:find|show|get|play|put on|pull up|look up|search for|watch)(?: me)?|(?:i (?:(?:want|would like|'d like|’d like) to|wanna)|let'?s|lemme|let me) (?:watch|see)) (?:a |the |that |some |another )?(?:youtube )?videos? (?:of|about|on|for|called|named|titled|where|showing) (.+)$""",
        RegexOption.IGNORE_CASE,
    )

    fun query(said: String): String? {
        val text = Said.tidy(said)
        val found = listOf(OPEN_AND, ON_YOUTUBE, SEARCH_YOUTUBE, A_VIDEO, YOUTUBE_FIRST).firstNotNullOfOrNull { it.matchEntire(text)?.groupValues?.get(1) }
        return found?.trim()?.trim('"', '\'', '“', '”')?.takeIf { it.isNotEmpty() }
    }
}
