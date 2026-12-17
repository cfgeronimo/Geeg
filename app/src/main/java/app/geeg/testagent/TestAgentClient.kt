package app.geeg.testagent

import org.json.JSONObject

/**
 * The laptop's testing agent, used from the N30 (cfg Dec 17: "Add the same testing agent on the phone
 * using the same API key"). The agent, its Claude API key and its guide all stay on the laptop app;
 * the phone only talks to its /testagent routes over the hand-off link with the phone token. Off by
 * default behind its Settings switch. Remove: this package, ui/testagent, the switch and its strings.
 */
class TestAgentClient(
    /** POSTs JSON to a laptop path: (HTTP status, body), or null when no route answered. */
    private val post: suspend (path: String, body: String) -> Pair<Int, String>?,
    /** POSTs JSON and hands each line of the reply to the callback as it comes: the HTTP status, or null when no route answered. */
    private val stream: suspend (path: String, body: String, onLine: (String) -> Unit) -> Int?,
) {
    sealed interface Event {
        data class Text(val text: String) : Event
        data class Tool(val id: String, val label: String) : Event
        data class ToolDone(val id: String, val ok: Boolean, val summary: String) : Event
        data class Approval(val card: Card) : Event
        data class Note(val text: String) : Event
        data class Error(val message: String) : Event
        data class Done(val label: String, val costUsd: Double) : Event
    }

    /** A Yes / No card the agent put up for cfg. [status] is open, yes or no. */
    data class Card(val id: String, val label: String, val what: String, val why: String, val status: String, val result: String) {
        val open: Boolean get() = status == "open"

        companion object {
            fun from(j: JSONObject) = Card(
                id = j.optString("id"),
                label = j.optString("label").ifBlank { j.optString("kind").replace('_', ' ').replaceFirstChar { it.uppercase() }.ifBlank { "Approve" } },
                what = j.optString("what"),
                why = j.optString("why"),
                status = j.optString("status", "open"),
                result = j.optString("result"),
            )
        }
    }

    /** Starts a new chat on the laptop: its id, or null with [onError] told why. */
    suspend fun newChat(onError: (String) -> Unit = {}): Long? {
        val (code, body) = post("/testagent/conversations", "{}") ?: return null.also { onError(NOT_REACHED) }
        if (code == 401 || code == 403) return null.also { onError(NO_ENTRY) }
        val id = runCatching { JSONObject(body).getLong("id") }.getOrNull()
        if (id == null) onError("The laptop's test agent didn't start a chat (error $code).")
        return id
    }

    /** Sends [text] to chat [chat] and reports each event of the answer as it arrives. */
    suspend fun send(chat: Long, text: String, onEvent: (Event) -> Unit) {
        val body = JSONObject().put("text", text).put("model", "auto").toString()
        val parser = SseParser { name, data -> parse(name, data)?.let(onEvent) }
        val code = stream("/testagent/conversations/$chat/send", body) { parser.line(it) }
        parser.end()
        when {
            code == null -> onEvent(Event.Error(NOT_REACHED))
            code == 401 || code == 403 -> onEvent(Event.Error(NO_ENTRY))
            code !in 200..299 -> onEvent(Event.Error("The laptop's test agent answered with error $code."))
        }
    }

    suspend fun stop(chat: Long) {
        post("/testagent/conversations/$chat/stop", "{}")
    }

    /** cfg's tap on a card: the card as it is now, or null when the laptop could not be reached. */
    suspend fun answer(card: String, yes: Boolean): Card? {
        val (code, body) = post("/testagent/approvals/$card", JSONObject().put("answer", if (yes) "yes" else "no").toString()) ?: return null
        if (code !in 200..299) return null
        return runCatching { Card.from(JSONObject(body)) }.getOrNull()
    }

    companion object {
        const val NOT_REACHED = "Couldn't reach the laptop. The test agent needs the laptop link (Laptop hand-off on, same Wi-Fi or USB)."
        const val NO_ENTRY = "The laptop didn't let Geeg's token into the test agent. Update the Geeg Laptop app."

        /** One server-sent event (name and JSON data) as an [Event]; null for ones the phone doesn't show (thinking). */
        fun parse(name: String, data: String): Event? {
            val j = runCatching { JSONObject(data) }.getOrElse { JSONObject() }
            return when (name) {
                "text" -> Event.Text(j.optString("text"))
                "tool" -> Event.Tool(j.optString("id"), j.optString("label").ifBlank { j.optString("name") })
                "tool_done" -> Event.ToolDone(j.optString("id"), j.optBoolean("ok", true), j.optString("summary"))
                "approval" -> Event.Approval(Card.from(j))
                "note" -> Event.Note(j.optString("text"))
                "error" -> Event.Error(j.optString("message").ifBlank { "The test agent hit an error." })
                "done" -> Event.Done(j.optString("label").ifBlank { j.optString("model") }, j.optDouble("cost_usd", 0.0))
                else -> null
            }
        }
    }
}

/** Reads a text/event-stream line by line: "event: x", "data: {...}", then a blank line ends the event. */
class SseParser(private val onEvent: (name: String, data: String) -> Unit) {
    private var name = "message"
    private val data = StringBuilder()

    fun line(raw: String) {
        val line = raw.trimEnd('\r')
        when {
            line.isEmpty() -> flush()
            line.startsWith(":") -> Unit
            line.startsWith("event:") -> name = line.removePrefix("event:").trim()
            line.startsWith("data:") -> {
                if (data.isNotEmpty()) data.append('\n')
                data.append(line.removePrefix("data:").removePrefix(" "))
            }
        }
    }

    /** The stream ended: an event without its closing blank line still counts. */
    fun end() = flush()

    private fun flush() {
        if (data.isNotEmpty()) onEvent(name, data.toString())
        name = "message"
        data.setLength(0)
    }
}
