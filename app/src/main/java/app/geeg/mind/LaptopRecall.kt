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
    private val post: suspend (String) -> MemorySync.Reply?,
) {
    /** The highest line id the laptop said it holds; null until it has been asked. */
    @Volatile private var have: Long? = null

    /** Sends the lines the laptop lacks. True when the laptop is up to date afterwards. */
    suspend fun syncOnce(): Boolean {
        var held = have ?: send(emptyList(), more = false) ?: return false
        // The laptop holds more than the phone has: the phone's history was cleared, so start over.
        if (held > chats.lastId) held = 0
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
    fun due(): Boolean = have.let { it == null || it != chats.lastId }

    /** After the laptop was away it is asked again, in case its copy was reset. */
    fun forget() { have = null }

    private suspend fun send(lines: List<Line>, more: Boolean): Long? {
        val body = JSONObject().put("v", FORMAT).put("history", chats.historyId).put("lines", JSONArray(lines.map(::json))).put("more", more).toString()
        val reply = post(body)?.takeIf { it.code in 200..299 } ?: return null
        return runCatching { JSONObject(reply.body).getLong("have") }.getOrNull()
    }

    companion object {
        const val FORMAT = 1
        const val PAGE = 200
        const val MAX_ROUNDS = 10
        const val MAX_TEXT = 4_000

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

    data class Hit(val text: String, val source: String, val score: Double, val title: String?)

    /** Real matches only (score at or above the laptop's "good" value), best first; empty on any failure. */
    suspend fun search(question: String, k: Int = 5): List<Hit> {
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
                else Hit(text, h.optString("source", "memory"), score, h.optString("title").takeIf { it.isNotBlank() && !h.isNull("title") })
            }.sortedByDescending { it.score }
        }

        /** "what did I decide about the shelves", "what do you know about Sam", "do you remember …". */
        private val QUESTION = Regex(
            """^(?:hey |ok |okay )?(?:geeg,? )?(?:what (?:did|have) (?:i|we) (?:decide|say|tell you|mention|plan|talk|said|decided|told you|mentioned|planned|talked)\w*|what do you (?:know|remember)(?: about)?|do you remember|remind me what|when did (?:i|we)|did (?:i|we) ever|have (?:i|we) (?:ever )?(?:talked|said|decided|mentioned))\b""",
            RegexOption.IGNORE_CASE,
        )

        fun isMemoryQuestion(text: String): Boolean = QUESTION.containsMatchIn(text.trim())

        /** One line for the model's "keep in mind" message. Chat hits are quoted as past talk, not as facts. */
        fun line(hits: List<Hit>): String? {
            if (hits.isEmpty()) return null
            return "From cfg's saved memory and past chats (answer from these; say so if they don't cover it): " +
                hits.take(LINE_HITS).joinToString(" | ") { h ->
                    val from = if (h.source == "memory") "memory" else "past chat" + (h.title?.let { " \"$it\"" } ?: "")
                    "($from) " + h.text.replace(Regex("\\s+"), " ").take(LINE_CHARS)
                }
        }
    }
}
