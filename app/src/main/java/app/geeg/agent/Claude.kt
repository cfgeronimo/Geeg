package app.geeg.agent

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * Claude over Anthropic's own Messages interface (POST /v1/messages), as text. Pure, so it is tested.
 *
 * The key is an Anthropic API key from the Console, billed per request. It is not cfg's Claude
 * subscription: Anthropic allows that sign-in only in its own apps and in Claude Code, so there is
 * no "log in with Claude" here and none may be built (code.claude.com/docs/en/legal-and-compliance,
 * read Dec 18, 2026).
 *
 * A plain web request on purpose, not Anthropic's Java library: that library is a 40 MB JVM
 * package with no stated Android support, and one request does not need it. The shapes below are
 * the documented ones for API version [VERSION].
 */
object ClaudeWire {
    const val BASE = "https://api.anthropic.com/v1"

    /** This version takes no temperature, so none is sent. */
    const val VERSION = "2026-10-21"

    /**
     * Thinking counts against this limit, and a small one cuts the answer off. How long the answer
     * is, is asked for in words.
     */
    const val MAX_TOKENS = 16_000

    private const val STAND_IN = "server-side-fallback-2026-07-01"

    /**
     * Models whose safety check can decline a harmless request. For these Anthropic re-runs a declined
     * request on the model it recommends, inside the same call ("fallbacks": "default"); the answer
     * then says which model wrote it. Haiku has no such stand-in.
     */
    private val WITH_STAND_IN = setOf("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")

    /** [plain]: without the stand-in's header, for a model that has none. */
    fun headers(key: String, model: String? = null, plain: Boolean = false): Map<String, String> = buildMap {
        put("x-api-key", key)
        put("anthropic-version", VERSION)
        if (!plain && model in WITH_STAND_IN) put("anthropic-beta", STAND_IN)
    }

    /**
     * Thinking is left to the model (adaptive is its default); [purpose] only sets how hard it tries:
     * a quick step is "low", everything else "medium". [plain] leaves out what an older model refuses.
     */
    fun request(model: String, messages: List<BrainMessage>, purpose: Purpose, plain: Boolean = false): String = buildJsonObject {
        put("model", model)
        put("max_tokens", MAX_TOKENS)
        val system = messages.filter { it.role == "system" }.joinToString("\n\n") { it.text }
        if (system.isNotBlank()) put("system", system)
        put(
            "messages",
            buildJsonArray {
                // The first turn is the user's; an assistant line before it has nothing to answer.
                messages.filter { it.role != "system" }.dropWhile { it.role != "user" }.forEach { m ->
                    add(buildJsonObject { put("role", m.role); put("content", m.text) })
                }
            },
        )
        if (!plain) {
            put("output_config", buildJsonObject { put("effort", if (purpose == Purpose.QUICK) "low" else "medium") })
            if (model in WITH_STAND_IN) put("fallbacks", "default")
        }
    }.toString()

    /** [declined]: the safety check stopped the request (it comes back as a normal answer that says so). */
    data class Read(val text: String?, val model: String?, val declined: Boolean)

    fun read(body: String): Read {
        val root = runCatching { Json.parseToJsonElement(body) as? JsonObject }.getOrNull() ?: return Read(null, null, false)
        fun s(name: String) = (root[name] as? JsonPrimitive)?.takeIf { it.isString }?.content
        // The answer is a list of blocks; the thinking ones are not part of it.
        val text = (root["content"] as? JsonArray).orEmpty().joinToString("") { block ->
            val o = block as? JsonObject
            if ((o?.get("type") as? JsonPrimitive)?.content == "text") (o["text"] as? JsonPrimitive)?.content.orEmpty() else ""
        }.trim()
        return Read(text.takeIf { it.isNotEmpty() }, s("model"), declined = s("stop_reason") == "refusal")
    }
}
