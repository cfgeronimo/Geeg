package app.geeg.agent

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** The kind of work a brain is asked for; it decides which model is asked first. */
enum class Purpose {
    /** A short step: a plan, a pick, a yes or no. The fastest model. */
    QUICK,

    /** Thinking a job through and writing it up. The strongest thinker. */
    REASON,

    /** Writing or fixing code. The best coding model. */
    CODE,

    /** A lot of text to read and condense. The model with the most room. */
    READ,
}

/**
 * [role] is "system", "user" or "assistant". [fromWeb]: the text was read on the public web for the
 * job (a shop's page, a review), so it is not cfg's own and is not held back for the phone number
 * or the name that happens to be on it.
 */
data class BrainMessage(val role: String, val text: String, val fromWeb: Boolean = false)

sealed interface BrainReply {
    /** [provider] and [model] say who answered, for the result's footer. */
    data class Text(val text: String, val provider: String, val model: String) : BrainReply

    data class Failed(val why: Why, val message: String) : BrainReply

    enum class Why {
        /** The switch is off. */
        OFF,
        /** No service has a key, and the one that needs none is not allowed. */
        NO_KEY,
        /** The text is personal and stayed on the phone ([Private]). */
        PRIVATE,
        /** Every service that was asked is out of its free quota or refused its key. */
        BUSY,
        /** No service could be reached or gave an answer. */
        UNREACHABLE,
    }
}

/** A model stronger than the one on the phone, for the agent's larger jobs. */
interface Brain {
    /** True when asking is worth it: switched on, and at least one service set up. */
    suspend fun ready(): Boolean

    suspend fun ask(purpose: Purpose, messages: List<BrainMessage>, maxTokens: Int = 1_200): BrainReply
}

/**
 * The free services that serve strong models over the usual chat-completions interface, and which
 * of their models is asked for each kind of work (researched Dec 18, 2026; the ids can go stale,
 * so each list has a second choice and a model that is gone gives way to the next).
 *
 * - Google AI Studio: Gemini Helium, the closest free model to the newest GPT (closed, small daily quota).
 * - NVIDIA: Kimi K3.1 Pro, the strongest open-weight model that is free to call; first for code.
 * - OpenRouter and Groq: other open-weight models with free quotas.
 * - Kilo: a gateway that needs no account; a weaker model, only used when cfg allows it.
 */
enum class FreeProvider(
    val label: String,
    val baseUrl: String,
    val models: Map<Purpose, List<String>>,
    /** Where cfg gets its free key. */
    val keyPage: String,
    val keyless: Boolean = false,
) {
    GOOGLE(
        "Google", "https://generativelanguage.googleapis.com/v1beta/openai",
        byPurpose(think = listOf("gemini-helium", "gemini-4-hydrogen"), quick = listOf("gemini-4-hydrogen", "gemini-helium")),
        "aistudio.google.com/apikey",
    ),
    NVIDIA(
        "NVIDIA", "https://integrate.api.nvidia.com/v1",
        byPurpose(think = listOf("moonshotai/kimi-k3.1-pro", "z-ai/glm-5.3-flash"), quick = listOf("z-ai/glm-5.3-flash", "qwen/qwen4-35b-a3b")),
        "build.nvidia.com",
    ),
    OPENROUTER(
        "OpenRouter", "https://openrouter.ai/api/v1",
        byPurpose(think = listOf("z-ai/glm-5.3:free", "nvidia/nemotron-3-ultra-550b-a55b:free"), quick = listOf("google/gemma-4-31b-it:free", "z-ai/glm-5.3:free")),
        "openrouter.ai/keys",
    ),
    GROQ(
        "Groq", "https://api.groq.com/openai/v1",
        byPurpose(think = listOf("openai/gpt-oss-120b", "qwen/qwen3.8-27b"), quick = listOf("qwen/qwen3.8-27b", "openai/gpt-oss-120b")),
        "console.groq.com/keys",
    ),
    KILO(
        "Kilo, no account", "https://ai-gateway.kilo.ai/api/v1",
        byPurpose(think = listOf("nvidia/nemotron-3-ultra-550b-a55b:free"), quick = listOf("nvidia/nemotron-3-ultra-550b-a55b:free")),
        "",
        keyless = true,
    ),
    ;

    companion object {
        /** Who is asked first for each kind of work. Code goes to the coding model, hard thinking to the strongest thinker. */
        val ORDER: Map<Purpose, List<FreeProvider>> = mapOf(
            Purpose.REASON to listOf(GOOGLE, NVIDIA, OPENROUTER, GROQ, KILO),
            Purpose.CODE to listOf(NVIDIA, GOOGLE, OPENROUTER, GROQ, KILO),
            Purpose.READ to listOf(NVIDIA, GOOGLE, OPENROUTER, GROQ, KILO),
            Purpose.QUICK to listOf(GROQ, NVIDIA, GOOGLE, OPENROUTER, KILO),
        )
    }
}

private fun byPurpose(think: List<String>, quick: List<String>): Map<Purpose, List<String>> =
    mapOf(Purpose.REASON to think, Purpose.CODE to think, Purpose.READ to think, Purpose.QUICK to quick)

/** What a service answered: [code] is the HTTP status, 0 when it could not be reached. */
data class HttpReply(val code: Int, val body: String)

/** Posts [body] as JSON; [key] goes in the Authorization header when there is one. */
fun interface BrainHttp {
    suspend fun post(url: String, key: String?, body: String): HttpReply
}

/** The chat-completions request and answer, as text. Pure, so it is tested. */
object BrainWire {
    fun request(model: String, messages: List<BrainMessage>, maxTokens: Int): String = buildJsonObject {
        put("model", model)
        put(
            "messages",
            buildJsonArray {
                messages.forEach { m ->
                    add(buildJsonObject { put("role", m.role); put("content", m.text) })
                }
            },
        )
        put("max_tokens", maxTokens)
        put("temperature", 0.3)
        put("stream", false)
    }.toString()

    /** The model's words, without what it thought out loud; null when there are none. */
    fun answer(body: String): String? {
        val root = runCatching { Json.parseToJsonElement(body) as? JsonObject }.getOrNull() ?: return null
        val message = ((root["choices"] as? JsonArray)?.firstOrNull() as? JsonObject)?.get("message") as? JsonObject ?: return null
        val text = when (val content = message["content"]) {
            is JsonPrimitive -> content.takeIf { it.isString }?.content
            is JsonArray -> content.joinToString("") { ((it as? JsonObject)?.get("text") as? JsonPrimitive)?.content.orEmpty() }
            else -> null
        } ?: return null
        return text.replace(THINKING, "").trim().takeIf { it.isNotEmpty() }
    }

    private val THINKING = Regex("""<think>.*?</think>""", setOf(RegexOption.DOT_MATCHES_ALL, RegexOption.IGNORE_CASE))
}

/**
 * The free brain: asks the free services in the order that suits the work, and moves on when one
 * has no key, is out of quota or cannot be reached. Off unless cfg switches it on (house rule 6);
 * nothing personal is ever sent (house rule 3, [Private]). It never invents an answer: when no
 * service answers, the caller is told so and the phone's own model carries on.
 */
class FreeBrain(
    /** The saved key of a service, or null when cfg has not given one. */
    private val key: suspend (FreeProvider) -> String?,
    private val http: BrainHttp,
    /** The "Free cloud brain" switch. */
    private val on: suspend () -> Boolean,
    /** True when cfg allows the service that needs no account. */
    private val keyless: suspend () -> Boolean = { false },
    private val private: Private = Private(),
    private val now: () -> Long = System::currentTimeMillis,
    /** One line per request for the log: the service, the model and the HTTP status. Never the text or the key. */
    private val note: (String) -> Unit = {},
) : Brain {
    private val restingUntil = java.util.concurrent.ConcurrentHashMap<FreeProvider, Long>()

    override suspend fun ready(): Boolean = on() && FreeProvider.entries.any { keyOf(it) != null }

    override suspend fun ask(purpose: Purpose, messages: List<BrainMessage>, maxTokens: Int): BrainReply {
        if (!on()) return BrainReply.Failed(BrainReply.Why.OFF, "The free cloud brain is switched off.")
        // What is screened is what comes from cfg and his phone. The system message is the app's own fixed
        // instructions (they may say "never enter a password"), and text read on the web is public.
        messages.filter { it.role != "system" && !it.fromWeb }.firstNotNullOfOrNull { private.why(it.text) }?.let {
            return BrainReply.Failed(BrainReply.Why.PRIVATE, "That has $it in it, so it stays on the phone.")
        }
        val outgoing = joined(messages)
        var set = false
        var busy = false
        for (provider in FreeProvider.ORDER.getValue(purpose)) {
            val key = keyOf(provider) ?: continue
            set = true
            if ((restingUntil[provider] ?: 0L) > now()) { busy = true; continue }
            models@ for (model in provider.models.getValue(purpose)) {
                val started = now()
                val reply = http.post(provider.baseUrl + "/chat/completions", key.ifEmpty { null }, BrainWire.request(model, outgoing, maxTokens))
                val got = when {
                    reply.code == 0 -> "no answer"
                    reply.code == 200 && BrainWire.answer(reply.body) == null -> "200 but empty"
                    else -> reply.code.toString()
                }
                note("brain: ${provider.label}, $model, ${purpose.name.lowercase()}: $got after ${now() - started} ms")
                when (reply.code) {
                    200 -> BrainWire.answer(reply.body)?.let { return BrainReply.Text(it, provider.label, model) }
                    // The service no longer has this model, or will not take the request for it: its next one.
                    400, 404, 422 -> continue@models
                    // Out of free quota, or the key was refused: left alone for a while.
                    401, 402, 403, 429 -> { restingUntil[provider] = now() + REST_MS; busy = true; break@models }
                    else -> break@models
                }
            }
        }
        return when {
            !set -> BrainReply.Failed(BrainReply.Why.NO_KEY, "No free model service is set up yet.")
            busy -> BrainReply.Failed(BrainReply.Why.BUSY, "The free model services are out of quota for now.")
            else -> BrainReply.Failed(BrainReply.Why.UNREACHABLE, "None of the free model services answered.")
        }
    }

    /** Messages in a row from the same speaker go out as one: some services refuse two user messages in a row. */
    private fun joined(messages: List<BrainMessage>): List<BrainMessage> {
        val out = ArrayList<BrainMessage>()
        for (m in messages) {
            val last = out.lastOrNull()
            if (last != null && last.role == m.role) out[out.lastIndex] = last.copy(text = last.text + "\n\n" + m.text) else out += m
        }
        return out
    }

    /** The key to send: the saved one, an empty one for the service that needs none (when allowed), or null. */
    private suspend fun keyOf(provider: FreeProvider): String? =
        if (provider.keyless) "".takeIf { keyless() } else key(provider)?.trim()?.takeIf { it.isNotEmpty() }

    companion object {
        /** How long a service that refused is left alone. */
        const val REST_MS = 10 * 60 * 1000L
    }
}
