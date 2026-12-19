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
        /** No service has a key, and the ones that need none are not allowed. */
        NO_KEY,
        /** The text is personal and stayed on the phone ([Private]). */
        PRIVATE,
        /** Every service that was asked is out of its allowance or refused its key. */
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

/** How a service is spoken to. */
enum class Wire {
    /** The chat-completions interface nearly every service offers ([BrainWire]). */
    CHAT,

    /** Anthropic's own Messages interface ([ClaudeWire]). */
    CLAUDE,
}

/**
 * The model services Geegee can ask, and which of their models is asked for each kind of work.
 * Checked on Dec 18, 2026 against each service's own pages and model list. Ids go stale, so each
 * list has a second choice, a model that is gone gives way to the next, and cfg can pick any model
 * a service lists from its page.
 *
 * Free with a key and no card: Google to Z.ai. Free without an account: Kilo's gateway.
 * [paid] services bill cfg's own account per request and are never asked unless he picked them.
 * The first one, [home], is his own Claude subscription: Anthropic allows signing in with a plan only
 * in its own apps and in Claude Code (code.claude.com/docs/en/legal-and-compliance, read Dec 18), so
 * it asks the Claude Code that is signed in on his laptop. It bills nothing, and it too is asked only
 * when he picked it.
 *
 * Not here, because their free API use ended in 2026 (each one's own pricing page, Dec 18):
 * Cerebras (a card first), Mistral (free mode has no API use), Hugging Face (no free credit),
 * Ollama Cloud (pay per token), GitHub Models (retired July 30), Together, Chutes. Pollinations'
 * no-account address failed on every fresh request that day. NVIDIA lists Kimi K3.1 Pro, but its
 * page says "API access for this model is not available yet".
 */
enum class BrainProvider(
    val label: String,
    val baseUrl: String,
    val models: Map<Purpose, List<String>>,
    /** Where cfg gets its key. */
    val keyPage: String,
    val keyless: Boolean = false,
    val paid: Boolean = false,
    val wire: Wire = Wire.CHAT,
    /** Its allowance in a few words, for its page. */
    val allowance: String = "",
    /** What else cfg should know before he uses it: what it does with what is sent, a setting it needs. */
    val note: String = "",
    /** What cfg may call it besides its name, as the phone hears it. */
    val alsoCalled: List<String> = emptyList(),
    /** It also sells models: only the ones it marks as free are offered, and each has an allowance of its own. */
    val mixed: Boolean = false,
    /** False when it has no list of its models to ask for. */
    val lists: Boolean = true,
    /** How its key is written when it is more than one thing. */
    val keyHint: String = "",
    /**
     * It runs on cfg's own laptop and is reached at home only, over the cable or the home Wi-Fi
     * ([HomeHttp]). What is saved for it is a link made on the laptop, not a key from a website.
     */
    val home: Boolean = false,
) {
    PLAN(
        // No address of its own: where the laptop is comes with the link (HomeLink).
        "Claude plan", "",
        byPurpose(think = listOf("claude-sonnet-5-5", "claude-opus-5-5"), quick = listOf("claude-haiku-5-5", "claude-sonnet-5-5")),
        "",
        allowance = "Your own Claude subscription, through Claude Code on the laptop. Nothing is billed: it uses the plan's weekly usage, " +
            "and steps back at 85% so your builds keep their share",
        note = "It works at home with the laptop on, over Wi-Fi or the cable. Anywhere else, or when the plan is at its share, the free services answer instead.",
        // "Claude" alone is settled where it is known which of the two is set up (BrainSwitch).
        alsoCalled = listOf(
            "plan", "my plan", "claude plan", "my claude plan", "max plan", "my max plan", "subscription", "my subscription",
            "claude subscription", "my claude subscription", "weekly usage", "my weekly usage", "claude code", "laptop", "my laptop",
            "laptop claude", "claude on the laptop", "claude on my laptop",
        ),
        home = true,
    ),
    GOOGLE(
        "Google", "https://generativelanguage.googleapis.com/v1beta/openai",
        byPurpose(
            think = listOf("gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"),
            quick = listOf("gemini-3.5-flash-lite", "gemini-4-hydrogen"),
        ),
        "aistudio.google.com/apikey",
        allowance = "Free, with a daily limit per model that AI Studio shows. Gemini Helium is the strongest free model there is",
        note = "On the free tier Google may use what is sent to improve its products.",
        alsoCalled = listOf("gemini", "ai studio"),
    ),
    NVIDIA(
        "NVIDIA", "https://integrate.api.nvidia.com/v1",
        byPurpose(
            think = listOf("nvidia/nemotron-3-ultra-550b-a55b", "z-ai/glm-5.3-flash"),
            code = listOf("qwen/qwen4-35b-a3b", "nvidia/nemotron-3-ultra-550b-a55b"),
            quick = listOf("z-ai/glm-5.3-flash", "nvidia/nemotron-3.5-lightning-30b-a3b"),
        ),
        "build.nvidia.com",
        allowance = "Free for trying things out, about 40 requests a minute",
        alsoCalled = listOf("nemotron"),
    ),
    OPENROUTER(
        "OpenRouter", "https://openrouter.ai/api/v1",
        byPurpose(
            think = listOf("nvidia/nemotron-3-ultra-550b-a55b:free", "z-ai/glm-5.3:free"),
            code = listOf("z-ai/glm-5.3:free", "nvidia/nemotron-3-ultra-550b-a55b:free"),
            quick = listOf("google/gemma-4-31b-it:free", "nvidia/nemotron-3.5-lightning:free"),
        ),
        "openrouter.ai/keys",
        allowance = "Its free models: 20 requests a minute, 50 a day",
        note = "Its free models go to providers that may learn from what is sent. That has to be allowed once at openrouter.ai/settings/privacy, or every request is refused.",
        alsoCalled = listOf("open router"),
        mixed = true,
    ),
    GROQ(
        "Groq", "https://api.groq.com/openai/v1",
        byPurpose(think = listOf("openai/gpt-oss-120b", "qwen/qwen3.8-27b"), quick = listOf("openai/gpt-oss-20b", "qwen/qwen3.8-27b")),
        "console.groq.com/keys",
        allowance = "Free and very fast: 10 requests a minute and 100 a day per model, short texts only",
        note = "Groq says it does not train on what is sent.",
        // The phone hears "Groq" as "grok".
        alsoCalled = listOf("grok", "grock"),
    ),
    SAMBANOVA(
        "SambaNova", "https://api.sambanova.ai/v1",
        byPurpose(think = listOf("gpt-oss-120b", "gemma-4-31B-it"), quick = listOf("gemma-4-31B-it", "gpt-oss-120b")),
        "cloud.sambanova.ai/apis",
        allowance = "Free while no payment method is linked: 20 requests a day per model",
        alsoCalled = listOf("samba nova", "samba"),
    ),
    CLOUDFLARE(
        "Cloudflare", "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
        byPurpose(
            think = listOf("@cf/openai/gpt-oss-120b", "@cf/moonshotai/kimi-k2.5"),
            code = listOf("@cf/qwen/qwen3.8-27b", "@cf/openai/gpt-oss-120b"),
            quick = listOf("@cf/openai/gpt-oss-20b", "@cf/google/gemma-4-26b-a4b-it"),
        ),
        "dash.cloudflare.com/profile/api-tokens",
        allowance = "Free: 10,000 of its units a day, a few hundred requests",
        note = "Cloudflare says it does not train on what is sent.",
        alsoCalled = listOf("cloud flare", "workers ai"),
        lists = false,
        keyHint = "Two things with a colon between them: your account ID, then an API token that has Workers AI permission.",
    ),
    COHERE(
        "Cohere", "https://api.cohere.ai/compatibility/v1",
        byPurpose(
            think = listOf("command-a-reasoning-08-2025", "command-a-plus-05-2026"),
            code = listOf("command-a-plus-05-2026", "north-mini-code-1.0"),
            quick = listOf("command-r7b-12-2024", "command-a-plus-05-2026"),
        ),
        "dashboard.cohere.com/api-keys",
        allowance = "Free trial key: 1,000 requests a month, not for commercial use",
        alsoCalled = listOf("co here", "command"),
    ),
    ZAI(
        "Z.ai", "https://api.z.ai/api/paas/v4",
        byPurpose(think = listOf("glm-4.7-flash"), quick = listOf("glm-4.7-flash")),
        "z.ai/manage-apikey/apikey-list",
        allowance = "Free on its Flash model, one request at a time",
        note = "Z.ai says it does not train on what is sent through its API.",
        alsoCalled = listOf("z ai", "zai", "z dot ai", "glm", "zhipu"),
    ),
    DEEPSEEK(
        "DeepSeek", "https://api.deepseek.com",
        byPurpose(think = listOf("deepseek-v4-pro", "deepseek-flash"), quick = listOf("deepseek-flash", "deepseek-v4-pro")),
        "platform.deepseek.com/api_keys",
        paid = true,
        allowance = "Paid from your DeepSeek balance: about three cents a research job on V4 Pro, under a cent on Flash, half that off-peak",
        alsoCalled = listOf("deep seek", "deepsea", "deep sea"),
    ),
    CLAUDE(
        "Claude", ClaudeWire.BASE,
        byPurpose(think = listOf("claude-sonnet-5-5", "claude-opus-5-5"), quick = listOf("claude-sonnet-5-5", "claude-haiku-5-5")),
        "platform.claude.com/settings/keys",
        paid = true,
        wire = Wire.CLAUDE,
        allowance = "Paid per request from an Anthropic API account: a few cents a research job on Sonnet, well under a cent on Haiku",
        note = "This takes an Anthropic API key and bills it. Your subscription is the other one, Claude plan: Anthropic allows signing in with a plan " +
            "only in its own apps and in Claude Code, so that one asks Claude Code on the laptop.",
        // The phone hears "Claude" as "cloud" or "clawed" more often than not.
        alsoCalled = listOf("anthropic", "claud", "clawed", "cloud", "claude api", "claude key", "claude api key", "anthropic api"),
    ),
    KILO(
        "Kilo, no account", "https://ai-gateway.kilo.ai/api/v1",
        byPurpose(
            think = listOf("nvidia/nemotron-3-ultra-550b-a55b:free", "stealth/glyph-cluster", "nvidia/nemotron-3.5-super-vl:free", "kilo-auto/free"),
            // Flint is its coding model, but on Dec 18 it took 50 s and ran out of room on a short step: second.
            code = listOf("nvidia/nemotron-3-ultra-550b-a55b:free", "recursive/flint-v1.1:free", "kilo-auto/free"),
            quick = listOf("nvidia/nemotron-3-ultra-550b-a55b:free", "upstage/solar-mini-4-5-free", "kilo-auto/free"),
        ),
        "",
        keyless = true,
        allowance = "Free, no account, a limit per model that it does not publish",
        note = "Every free model on it may learn from what is sent.",
        alsoCalled = listOf("kilo"),
        mixed = true,
    ),
    ;

    /** Asked only when cfg picked it: it bills him, or it spends his own plan's usage. */
    val onlyPicked: Boolean get() = paid || home

    /** [said] names this service ("gemini" for Google, "grok" for Groq as the phone hears it). */
    fun isCalled(said: String): Boolean {
        val heard = Said.norm(said)
        return (alsoCalled + label.substringBefore(',')).any { Said.norm(it) == heard }
    }

    companion object {
        /**
         * Who is asked first for each kind of work when cfg has not picked: hard thinking to the strongest
         * thinker, a lot of reading to the models with the most room, quick steps to the fastest service.
         * Groq is last for the long ones: its free plan takes short texts only. The free services not named
         * here follow in the order above; the ones that need no account come last.
         */
        private val FIRST: Map<Purpose, List<BrainProvider>> = mapOf(
            Purpose.REASON to listOf(GOOGLE, NVIDIA, OPENROUTER, SAMBANOVA, CLOUDFLARE, COHERE, ZAI, GROQ),
            Purpose.CODE to listOf(GOOGLE, OPENROUTER, NVIDIA, CLOUDFLARE, SAMBANOVA, COHERE, ZAI, GROQ),
            Purpose.READ to listOf(GOOGLE, NVIDIA, OPENROUTER, CLOUDFLARE, COHERE, ZAI, SAMBANOVA, GROQ),
            Purpose.QUICK to listOf(GROQ, NVIDIA, GOOGLE, OPENROUTER),
        )

        /** The free services in the order they are asked for [purpose]. A paid one and cfg's own plan are never in it. */
        fun order(purpose: Purpose): List<BrainProvider> {
            val free = entries.filter { !it.onlyPicked }
            val first = FIRST.getValue(purpose)
            return first + free.filter { it !in first && !it.keyless } + free.filter { it.keyless && it !in first }
        }

        /** A word for one model of a service: "sonnet" is Claude's Sonnet. */
        private val MODEL_WORDS: Map<String, Pair<BrainProvider, String>> = mapOf(
            "sonnet" to (CLAUDE to "claude-sonnet-5-5"),
            "opus" to (CLAUDE to "claude-opus-5-5"),
            "haiku" to (CLAUDE to "claude-haiku-5-5"),
            "fable" to (CLAUDE to "claude-fable-5-2"),
        )

        /** The service [said] is the name of ("gemini", "the Google one"); null when it is not just a service's name. */
        fun exactly(said: String): BrainProvider? {
            val heard = Said.norm(said).removePrefix("the ").removeSuffix(" one").trim()
            return if (heard.isEmpty()) null else entries.firstOrNull { it.isCalled(heard) }
        }

        /** The service [said] names, and its model when the word names one ("sonnet"); null when it names none. */
        fun named(said: String): BrainChoice? {
            val heard = Said.norm(said).removePrefix("the ").removeSuffix(" one").trim()
            if (heard.isEmpty()) return null
            entries.firstOrNull { it.isCalled(heard) }?.let { return BrainChoice(it) }
            // "claude sonnet", "sonnet 5.5": a word that names a model decides.
            val words = heard.split(' ')
            MODEL_WORDS.entries.firstOrNull { it.key in words }?.let { return BrainChoice(it.value.first, it.value.second) }
            // "the google one", "nvidia's nemotron": the first service one of the words names.
            return entries.firstOrNull { p -> words.any { w -> p.isCalled(w) } }?.let { BrainChoice(it) }
        }
    }
}

private fun byPurpose(think: List<String>, quick: List<String>, code: List<String> = think): Map<Purpose, List<String>> =
    mapOf(Purpose.REASON to think, Purpose.CODE to code, Purpose.READ to think, Purpose.QUICK to quick)

/** cfg's pick: a service and, when he chose one, a model of it. No pick at all means automatic. */
data class BrainChoice(val provider: BrainProvider, val model: String? = null)

/** What a service answered: [code] is the HTTP status, 0 when it could not be reached. */
data class HttpReply(val code: Int, val body: String, /** From its Retry-After header, when it sent one. */ val retryAfterSeconds: Long? = null)

/** Sends [body] as JSON with [headers]; a null [body] only asks (GET). */
fun interface BrainHttp {
    suspend fun send(url: String, headers: Map<String, String>, body: String?): HttpReply
}

/** The chat-completions request and answer, as text. Pure, so it is tested. */
object BrainWire {
    /**
     * [lean]: without the settings some models refuse (the newest OpenAI ones take no temperature and
     * call the limit "max_completion_tokens").
     */
    fun request(model: String, messages: List<BrainMessage>, maxTokens: Int, lean: Boolean = false, effort: String? = null): String = buildJsonObject {
        put("model", model)
        put(
            "messages",
            buildJsonArray {
                messages.forEach { m ->
                    add(buildJsonObject { put("role", m.role); put("content", m.text) })
                }
            },
        )
        if (lean) {
            put("max_completion_tokens", maxTokens)
        } else {
            put("max_tokens", maxTokens)
            put("temperature", 0.3)
        }
        // How hard to think, where a service takes the hint (cfg's plan on the laptop does).
        if (effort != null) put("reasoning_effort", effort)
        put("stream", false)
    }.toString()

    private fun root(body: String): JsonObject? = runCatching { Json.parseToJsonElement(body) as? JsonObject }.getOrNull()

    private fun choice(body: String): JsonObject? = (root(body)?.get("choices") as? JsonArray)?.firstOrNull() as? JsonObject

    /** The model's words, without what it thought out loud; null when there are none. */
    fun answer(body: String): String? {
        val message = choice(body)?.get("message") as? JsonObject ?: return null
        val text = when (val content = message["content"]) {
            is JsonPrimitive -> content.takeIf { it.isString }?.content
            is JsonArray -> content.joinToString("") { ((it as? JsonObject)?.get("text") as? JsonPrimitive)?.content.orEmpty() }
            else -> null
        } ?: return null
        return text.replace(THINKING, "").trim().takeIf { it.isNotEmpty() }
    }

    /** The answer stopped at its token limit: a model that thinks first can spend the whole limit on that. */
    fun ranOut(body: String): Boolean = (choice(body)?.get("finish_reason") as? JsonPrimitive)?.content == "length"

    /** The model that really answered, as a gateway that picks one itself reports it. */
    fun servedBy(body: String): String? = (root(body)?.get("model") as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.isNotBlank() }

    /** A refusal's own words, where it gives them as {"error": {"message": ...}}. */
    fun error(body: String): String? =
        ((root(body)?.get("error") as? JsonObject)?.get("message") as? JsonPrimitive)?.takeIf { it.isString }?.content?.trim()?.takeIf { it.isNotEmpty() }

    /** The one line a service at home says about itself ({"line": ...}). */
    fun line(body: String): String? = (root(body)?.get("line") as? JsonPrimitive)?.takeIf { it.isString }?.content?.trim()?.takeIf { it.isNotEmpty() }

    /** Where a service at home says its laptop is today ({"addresses": ["192.168.1.30:8780"]}). */
    fun addresses(body: String): List<String> =
        (root(body)?.get("addresses") as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content }.orEmpty()

    /** A refusal (HTTP 400) that names one of the settings [request] can leave out. */
    fun wantsLean(body: String): Boolean = LEAN.containsMatchIn(body)

    private val THINKING = Regex("""<think>.*?</think>""", setOf(RegexOption.DOT_MATCHES_ALL, RegexOption.IGNORE_CASE))
    private val LEAN = Regex("""temperature|max_tokens|max_completion_tokens""", RegexOption.IGNORE_CASE)
}

/** One model a service lists. [trains]: the service says it may learn from what is sent. */
data class BrainModel(val id: String, val name: String? = null, val free: Boolean = true, val trains: Boolean? = null)

/** A service's model list, as text. Pure, so it is tested. */
object BrainModels {
    /** The models in a "/models" answer: `{"data": [...]}` as nearly all send it, or a bare list. */
    fun parse(body: String): List<BrainModel> {
        val root = runCatching { Json.parseToJsonElement(body) }.getOrNull() ?: return emptyList()
        val list = when (root) {
            is JsonArray -> root
            is JsonObject -> root["data"] as? JsonArray ?: root["models"] as? JsonArray
            else -> null
        } ?: return emptyList()
        return list.mapNotNull { item ->
            val o = item as? JsonObject ?: return@mapNotNull null
            fun s(name: String) = (o[name] as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.isNotBlank() }
            fun flag(name: String) = (o[name] as? JsonPrimitive)?.content?.toBooleanStrictOrNull()
            val id = s("id") ?: s("name") ?: return@mapNotNull null
            // A gateway says what its models write: one that only draws or sings is not a brain.
            val writes = ((o["architecture"] as? JsonObject)?.get("output_modalities") as? JsonArray)?.map { (it as? JsonPrimitive)?.content }
            if (writes != null && "text" !in writes) return@mapNotNull null
            val pricing = o["pricing"] as? JsonObject
            fun zero(name: String) = (pricing?.get(name) as? JsonPrimitive)?.content?.toDoubleOrNull() == 0.0
            val free = flag("isFree") ?: (id.endsWith(":free") || pricing != null && zero("prompt") && zero("completion"))
            BrainModel(id, s("display_name") ?: s("name")?.takeIf { it != id }, free, flag("mayTrainOnYourPrompts"))
        }.distinctBy { it.id }
    }

    /** What is offered to cfg for [provider]: chat models only, only the free ones where it also sells, its own picks first. */
    fun offered(provider: BrainProvider, all: List<BrainModel>): List<BrainModel> {
        val own = provider.models.values.flatten().distinct()
        return all.asSequence()
            .filter { m -> NOT_CHAT.none { it in m.id.lowercase() } }
            .filter { !provider.mixed || it.free }
            .sortedWith(compareBy<BrainModel> { own.indexOf(it.id).let { i -> if (i < 0) Int.MAX_VALUE else i } }.thenBy { it.id.lowercase() })
            .toList()
    }

    /** Models that embed, rank, guard, draw, speak or listen: not for a question. */
    private val NOT_CHAT = listOf(
        "embed", "rerank", "guard", "whisper", "tts", "speech", "audio", "voice", "image", "imagen", "lyria", "veo", "video", "clip", "ocr",
        "moderation", "translate", "toolcall", "pii", "detector", "calibration", "retriever", "safety", "topic-control", "decider",
    )
}
