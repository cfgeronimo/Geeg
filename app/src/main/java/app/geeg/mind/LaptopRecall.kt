package app.geeg.mind

import app.geeg.conversation.ConversationStore
import app.geeg.conversation.Line
import org.json.JSONArray
import org.json.JSONObject

/**
 * Finish plan step 7.7: the laptop keeps a read-only copy of Geeg's conversations and searches
 * memory and old chats by meaning. Both ride on the "Share memory with the laptop" switch and the
 * phone token. Nothing comes back into the phone's history. Remove: delete this file and its lines
 * in AppContainer and MindLayer.
 *
 * Chats: POST /mind/chats {"v":1,"history":<changes when the phone's history is cleared>,"lines":[{id,c,role,text,via,at}],"more"} answers {"have": highest id held}.
 * Search: POST /mind/search {"q","k"} answers {"hits":[{text,source,at,score,title}],"good":0.35}.
 */
class ChatSync(
    private val chats: ConversationStore,
    /** What cfg had Geeg forget (H12): matching lines go out as a placeholder and are named in "hide". */
    private val forgotten: Forgotten? = null,
    private val post: suspend (String) -> MemorySync.Reply?,
) {
    /** How many forgotten items the laptop has been told about; a new one makes a sync due. */
    @Volatile private var toldForgotten = 0

    /** The highest line id the laptop said it holds; null until it has been asked. */
    @Volatile private var have: Long? = null

    /** Sends the lines the laptop lacks. True when the laptop is up to date afterwards. */
    suspend fun syncOnce(): Boolean {
        var held = have ?: send(emptyList(), more = false) ?: return false
        // The laptop holds more than the phone has: the phone's history was cleared, so start over.
        if (held > chats.lastId) held = 0
        // Something new was forgotten: tell the laptop which lines it holds to hide, even with nothing else to send.
        val forgottenNow = forgotten?.size ?: 0
        if (forgottenNow != toldForgotten) {
            send(emptyList(), more = false) ?: return false
            toldForgotten = forgottenNow
        }
        repeat(MAX_ROUNDS) {
            val page = chats.linesAfter(held, PAGE)
            if (page.isEmpty()) { have = held; return true }
            val more = chats.lastId > page.last().id
            val answer = send(page, more) ?: return false
            // No progress means the laptop refused the page; try again on a later tick.
            if (answer <= held) { have = null; return false }
            held = answer
            have = held
        }
        return chats.lastId <= held
    }

    /** True when there is something to send (or the laptop hasn't been asked yet). */
    fun due(): Boolean = have.let { it == null || it != chats.lastId } || (forgotten?.size ?: 0) != toldForgotten

    /** After the laptop was away it is asked again, in case its copy was reset. */
    fun forget() { have = null }

    private suspend fun send(lines: List<Line>, more: Boolean): Long? {
        val hide = forgotten?.let { f -> runCatching { f.hidden(chats.linesAfter(0, Int.MAX_VALUE)).takeLast(MAX_HIDE) }.getOrNull() }.orEmpty()
        val body = JSONObject().put("v", FORMAT).put("history", chats.historyId)
            .put("lines", JSONArray(lines.map { line -> json(line).apply { if (line.id in hide) put("text", Forgotten.PLACEHOLDER) } }))
            .put("more", more)
            // Every hidden line id, each time (the laptop just applies it again): it drops them from its search.
            .apply { if (forgotten != null) put("hide", JSONArray(hide)) }
            .toString()
        val reply = post(body)?.takeIf { it.code in 200..299 } ?: return null
        return runCatching { JSONObject(reply.body).getLong("have") }.getOrNull()
    }

    companion object {
        const val FORMAT = 1
        const val PAGE = 200
        const val MAX_ROUNDS = 10
        const val MAX_TEXT = 4_000
        const val MAX_HIDE = 2_000

        fun json(line: Line): JSONObject = JSONObject()
            .put("id", line.id)
            .put("c", line.conversation)
            .put("role", line.message.role.name)
            .put("text", line.message.text.take(MAX_TEXT))
            .put("via", line.channel.name)
            .put("at", line.atMillis)
    }
}

/** The laptop's search over memory and past chats; the phone's keyword search stays the fallback. */
class LaptopRecall(private val post: suspend (String) -> MemorySync.Reply?) {

    /** [good] is the laptop's bar for a real match at the time of the search. */
    data class Hit(
        val text: String,
        val source: String,
        val score: Double,
        val title: String?,
        val good: Double = DEFAULT_GOOD,
        /** The laptop reranker's own match probability, 0 to 1, when it ran (plan 7.12a); null otherwise. */
        val rerank: Double? = null,
    )

    /** How much of the matches the phone model is given: a quick look, or one deeper look. */
    enum class Depth {
        /** One note, in full: the reranker is sure which one answers the question. Fastest to read. */
        ONE, SHORT, DEEP
    }

    /** Real matches only (score at or above the laptop's "good" value), best first; empty on any failure. */
    suspend fun search(question: String, k: Int = SEARCH_HITS): List<Hit> {
        val reply = post(JSONObject().put("q", question.take(500)).put("k", k).toString())?.takeIf { it.code in 200..299 } ?: return emptyList()
        return runCatching { parse(reply.body) }.getOrDefault(emptyList()).take(k)
    }

    companion object {
        const val DEFAULT_GOOD = 0.35
        const val TIMEOUT_MS = 2_000L

        /**
         * The phone model reads this line fresh at about 50 tokens a second, so it stays small: the
         * best 2 matches of 200 characters (about 100 tokens, 2 s). Four of 300 took 14.7 s to answer.
         */
        const val LINE_HITS = 2
        const val LINE_CHARS = 200

        fun parse(body: String): List<Hit> {
            val o = JSONObject(body)
            val good = o.optDouble("good", DEFAULT_GOOD).takeIf { !it.isNaN() } ?: DEFAULT_GOOD
            val hits = o.optJSONArray("hits") ?: return emptyList()
            return (0 until hits.length()).mapNotNull { i ->
                val h = hits.optJSONObject(i) ?: return@mapNotNull null
                val text = h.optString("text").trim()
                val score = h.optDouble("score", 0.0)
                if (text.isEmpty() || score.isNaN() || score < good) null
                else Hit(text, h.optString("source", "memory"), score, h.optString("title").takeIf { it.isNotBlank() && !h.isNull("title") }, good,
                    // A value outside 0 to 1 is a raw score, which the bars below don't fit: ignored.
                    (if (h.has("rerank") && !h.isNull("rerank")) h.optDouble("rerank") else Double.NaN).takeIf { !it.isNaN() && it in 0.0..1.0 })
            }.sortedByDescending { it.score }
        }

        /** "what did I decide about the shelves", "what do you know about Sam", "do you remember …". */
        private val QUESTION = Regex(
            """^(?:hey |ok |okay )?(?:geeg,? )?(?:what (?:did|have) (?:i|we) (?:decide|say|tell you|mention|plan|talk|said|decided|told you|mentioned|planned|talked)\w*|what do you (?:know|remember)(?: about)?|do you remember|remind me what|when did (?:i|we)|did (?:i|we) ever|have (?:i|we) (?:ever )?(?:talked|said|decided|mentioned))\b""",
            RegexOption.IGNORE_CASE,
        )

        fun isMemoryQuestion(text: String): Boolean = QUESTION.containsMatchIn(text.trim())

        /** What the question sorter picks before memory is searched at all. */
        enum class Look { NONE, QUICK, DEEP }

        /** "where's my passport", "what's our wifi password", "who is my dentist": about cfg, so worth a quick look. */
        private val PERSONAL = Regex(
            """^(?:hey |ok |okay )?(?:geeg,? )?(?:what|where|when|who|which|how)(?:'s|'re| is| are| was| were| did| do| does)? (?:(?:the|that|those|this) \w+ (?:i|we) |(?:i|we) |my |our )|^(?:what|which) \w+ (?:did|do|have) (?:i|we) """,
            RegexOption.IGNORE_CASE,
        )

        /** Things the tools or plain chat answer; memory is never searched for these. */
        private val NO_LOOK = Regex(
            """^(?:hey |ok |okay )?(?:geeg,? )?(?:hi|hello|hey|thanks|thank you|yes|no|okay|ok|stop|cancel|never ?mind)\b|\b(?:weather|forecast|temperature outside|what time is it|what'?s the time|timer|alarm|battery|volume|brightness|percent of|plus|minus|times|divided by)\b|\bhow (?:do|can|should|would|could) (?:i|we|you)\b|^(?:call|text|open|play|pause|set|turn|start|send|remind me to|remind me when|queue|skip|mute)\b""",
            RegexOption.IGNORE_CASE,
        )

        /**
         * The question sorter (rules only, no model, so it costs nothing): no look-up for commands,
         * sums and small talk; a deep look for decisions, dates and history; a quick look for other
         * questions about cfg's own things. [depthFor] can still deepen a quick look once the
         * matches are in.
         */
        fun sort(question: String): Look {
            val q = question.trim()
            val memory = isMemoryQuestion(q)
            return when {
                q.length < 6 -> Look.NONE
                !memory && NO_LOOK.containsMatchIn(q) -> Look.NONE
                memory && NEEDS_DEPTH.containsMatchIn(q) -> Look.DEEP
                memory || PERSONAL.containsMatchIn(q) -> Look.QUICK
                else -> Look.NONE
            }
        }

        /** Asked for, so the deeper look has more to choose from; the quick look still shows only [LINE_HITS]. */
        const val SEARCH_HITS = 6
        /** A deeper look: up to this many matches, the best [DEEP_FULL] at [DEEP_CHARS] characters. */
        const val DEEP_HITS = 3
        const val DEEP_FULL = 2
        /** About 275 tokens in all, some 5 s of reading on the phone; a call says [app.geeg.call.LOOK_FURTHER_LEAD] first. */
        const val DEEP_CHARS = 450
        /** The best match is "low" within this much of the laptop's bar; matches this close together are a toss-up. */
        /**
         * Reranker bars (provisional until measured on the 7.10 made-up set): the top note is
         * clearly the answer, the next one clearly isn't, and below the low bar nothing is sure.
         */
        const val RERANK_SURE = 0.8
        const val RERANK_REST = 0.4
        const val RERANK_LOW = 0.3
        const val LOW_MARGIN = 0.1
        const val CLOSE_MARGIN = 0.05

        private val LOOK_FURTHER = Regex(
            """^(?:hey |ok |okay |no,? |please )?(?:geeg,? )?(?:can you |could you |please )?(?:look|dig|search|check|think)(?: a (?:bit|little))? (?:further|deeper|harder|again|more|some more)\b|^(?:keep looking|look it up again|have a deeper look|take a deeper look|go deeper|are you sure\??|that'?s not (?:it|all)|there'?s more|what else)$""",
            RegexOption.IGNORE_CASE,
        )

        /** "look further", "dig deeper", "are you sure?": cfg wants the last memory question looked at again, properly. */
        fun askedToLookFurther(text: String): Boolean = LOOK_FURTHER.containsMatchIn(text.trim().trimEnd('.', '!'))

        /** Questions that a couple of short snippets rarely answer: decisions, dates, history, "everything". */
        private val NEEDS_DEPTH = Regex(
            """\b(what (?:did|have) (?:i|we) decide\w*|why did (?:i|we)|when (?:did|was|were)|what (?:date|day|time) (?:did|was)|how long ago|how many times|first time|last time|the history of|over time|so far|everything|all (?:the|my|of)|list (?:the|my|all)|how did (?:i|we)|what changed|before (?:that|then)|used to)\b""",
            RegexOption.IGNORE_CASE,
        )

        /**
         * Geeg decides by itself when a quick look isn't enough: the kind of question (decisions,
         * dates, history), a best match that only just counts, matches too close to tell apart, or
         * a best match that the quick look would cut off.
         */
        fun depthFor(question: String, hits: List<Hit>): Depth {
            if (hits.isEmpty()) return Depth.SHORT
            val best = hits.first()
            // With the reranker's own score the bars mean the same for every question.
            val sure = best.rerank
            if (sure != null) {
                // A second match the reranker didn't read is "no opinion", not a low score.
                val second = hits.getOrNull(1)
                val restIsWeak = second == null || (second.rerank != null && second.rerank <= RERANK_REST)
                if (sure >= RERANK_SURE && restIsWeak) return Depth.ONE
                if (sure < RERANK_LOW) return Depth.DEEP
            }
            return when {
                NEEDS_DEPTH.containsMatchIn(question) -> Depth.DEEP
                best.score < best.good + LOW_MARGIN -> Depth.DEEP
                hits.size >= 3 && best.score - hits[2].score < CLOSE_MARGIN -> Depth.DEEP
                hits.take(LINE_HITS).any { it.text.length > LINE_CHARS } -> Depth.DEEP
                else -> Depth.SHORT
            }
        }

        private val UNSURE = Regex(
            """\b(i (?:don'?t|do not) (?:know|have|see|recall|remember)|i'?m not sure|i am not sure|not sure (?:what|when|if|about)|no (?:record|note|memory) of|(?:can'?t|cannot|couldn'?t) (?:find|recall|remember|tell)|nothing (?:saved|about)|you (?:haven'?t|didn'?t) (?:told|tell|mention)|don'?t cover)\b""",
            RegexOption.IGNORE_CASE,
        )

        /** The model's answer says it doesn't know: worth one deeper look before cfg hears that. */
        fun soundsUnsure(answer: String): Boolean = UNSURE.containsMatchIn(answer)

        /** One line for the model's "keep in mind" message. Chat hits are quoted as past talk, not as facts. */
        fun line(hits: List<Hit>, depth: Depth = Depth.SHORT): String? {
            if (hits.isEmpty()) return null
            if (depth == Depth.ONE) {
                val h = hits.first()
                val from = if (h.source == "memory") "memory" else "past chat" + (h.title?.let { " \"$it\"" } ?: "")
                return "From cfg's saved memory and past chats (answer from this; say so if it doesn't cover it): ($from) " +
                    h.text.replace(Regex("\\s+"), " ").take(DEEP_CHARS)
            }
            if (depth == Depth.DEEP) {
                return "You looked further into cfg's saved memory and past chats (answer from these; put them together; say plainly if they still don't cover it): " +
                    hits.take(DEEP_HITS).withIndex().joinToString(" | ") { (i, h) ->
                        val from = if (h.source == "memory") "memory" else "past chat" + (h.title?.let { " \"$it\"" } ?: "")
                        "($from) " + h.text.replace(Regex("\\s+"), " ").take(if (i < DEEP_FULL) DEEP_CHARS else LINE_CHARS)
                    }
            }
            return "From cfg's saved memory and past chats (answer from these; say so if they don't cover it): " +
                hits.take(LINE_HITS).joinToString(" | ") { h ->
                    val from = if (h.source == "memory") "memory" else "past chat" + (h.title?.let { " \"$it\"" } ?: "")
                    "($from) " + h.text.replace(Regex("\\s+"), " ").take(LINE_CHARS)
                }
        }
    }
}
