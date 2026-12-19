package app.geeg.agent

/**
 * The cloud brain: asks model services on the internet for the agent's larger jobs. Left to itself
 * it asks the free services in the order that suits the work and moves on when one has no key, is
 * out of its allowance or cannot be reached. When cfg has picked a service ([choice]) that one is
 * asked first, with the model he chose; a service that bills him, and his own Claude plan on the
 * laptop, are asked only when he picked them.
 * Off unless cfg switches it on (house rule 6); nothing personal is ever sent, whoever is asked
 * (house rule 3, [Private]). It never invents an answer: when no service answers, the caller is
 * told so and the phone's own model carries on.
 */
class CloudBrain(
    /** The saved key of a service, or null when cfg has not given one. */
    private val key: suspend (BrainProvider) -> String?,
    private val http: BrainHttp,
    /** The "Cloud brain" switch. */
    private val on: suspend () -> Boolean,
    /** True when cfg allows the services that need no account. */
    private val keyless: suspend () -> Boolean = { false },
    private val private: Private = Private(),
    private val now: () -> Long = System::currentTimeMillis,
    /** One line per request for the log: the service, the model and the HTTP status. Never the text or the key. */
    private val note: (String) -> Unit = {},
    /** The service cfg picked, and his model of it; null = automatic. */
    private val choice: suspend () -> BrainChoice? = { null },
    /** The way to a service on cfg's own laptop ([BrainProvider.home]); null where there is none. */
    private val home: HomeHttp? = null,
) : Brain {

    /** The last thing known about a service, for its row: [words] reads on after its name. */
    data class Health(val at: Long, val ok: Boolean, val words: String, val model: String? = null)

    private val restingUntil = java.util.concurrent.ConcurrentHashMap<BrainProvider, Long>()

    /** On a gateway each free model has an allowance of its own: one that is spent rests alone. */
    private val modelRestingUntil = java.util.concurrent.ConcurrentHashMap<String, Long>()
    private val healths = java.util.concurrent.ConcurrentHashMap<BrainProvider, Health>()

    /** Services whose key was refused: not asked again until the key changes ([forget]). */
    private val refused = java.util.Collections.newSetFromMap(java.util.concurrent.ConcurrentHashMap<BrainProvider, Boolean>())

    fun health(provider: BrainProvider): Health? = healths[provider]

    /** [provider]'s key changed: what was held against the old one is dropped. */
    fun forget(provider: BrainProvider) {
        restingUntil.remove(provider)
        modelRestingUntil.keys.removeAll { it.startsWith(provider.name + " ") }
        refused.remove(provider)
        healths.remove(provider)
    }

    /** True when [provider] can be asked at all: it has a key, or needs none and those are allowed. */
    suspend fun usable(provider: BrainProvider): Boolean = keyOf(provider) != null

    override suspend fun ready(): Boolean {
        if (!on()) return false
        val picked = choice()?.provider
        // A service that bills, and his own plan, are only counted when cfg picked them.
        return BrainProvider.entries.any { (!it.onlyPicked || it == picked) && keyOf(it) != null }
    }

    override suspend fun ask(purpose: Purpose, messages: List<BrainMessage>, maxTokens: Int): BrainReply {
        if (!on()) return BrainReply.Failed(BrainReply.Why.OFF, "The cloud brain is switched off.")
        // What is screened is what comes from cfg and his phone. The system message is the app's own fixed
        // instructions (they may say "never enter a password"), and text read on the web is public.
        messages.filter { it.role != "system" && !it.fromWeb }.firstNotNullOfOrNull { private.why(it.text) }?.let {
            return BrainReply.Failed(BrainReply.Why.PRIVATE, "That has $it in it, so it stays on the phone.")
        }
        val outgoing = joined(messages)
        val picked = choice()
        val order = BrainProvider.order(purpose).let { free -> if (picked == null) free else listOf(picked.provider) + free.filter { it != picked.provider } }
        var set = false
        var busy = false
        for (provider in order) {
            val key = keyOf(provider) ?: continue
            set = true
            if (provider in refused || (restingUntil[provider] ?: 0L) > now()) { busy = true; continue }
            val models = (listOfNotNull(picked?.takeIf { it.provider == provider }?.model) + provider.models.getValue(purpose)).distinct()
            models@ for (model in models) {
                if ((modelRestingUntil[provider.name + " " + model] ?: 0L) > now()) { busy = true; continue@models }
                val started = now()
                val got = attempt(provider, key, model, purpose, outgoing, maxTokens)
                note("brain: ${provider.label}, $model, ${purpose.name.lowercase()}: ${got.words} after ${now() - started} ms")
                when (got) {
                    is Got.Text -> {
                        healths[provider] = Health(now(), true, "answered", got.model ?: model)
                        return BrainReply.Text(got.text, provider.label, got.model ?: model)
                    }
                    // A free model now and then answers with nothing: the service's next one.
                    Got.Empty -> { healths[provider] = Health(now(), false, "answered with nothing", model); continue@models }
                    Got.Declined -> { healths[provider] = Health(now(), false, "declined that request", model); break@models }
                    is Got.Status -> {
                        // Out of its allowance, or a key that was refused: "busy", not "unreachable", if nobody answers.
                        if (got.code in SPENT || got.code == BAD_KEY && !provider.keyless) busy = true
                        if (held(provider, model, got)) break@models else continue@models
                    }
                }
            }
        }
        return when {
            !set -> BrainReply.Failed(BrainReply.Why.NO_KEY, "No model service is set up yet.")
            busy -> BrainReply.Failed(BrainReply.Why.BUSY, "The model services are out of their allowance for now.")
            else -> BrainReply.Failed(BrainReply.Why.UNREACHABLE, "None of the model services answered.")
        }
    }

    /**
     * What a refusal means for [provider]; false when only [model] is the trouble and the service's
     * next model is worth asking.
     */
    private fun held(provider: BrainProvider, model: String, got: Got.Status): Boolean {
        // A gateway that needs no account still wants one for some of its models, and a key may not cover every model.
        val notAllowed = got.code == NOT_ALLOWED || got.code == BAD_KEY && provider.keyless
        // A gateway's free models each have their own allowance, and so have the models of cfg's plan (Dec 18: Fable's
        // own weekly limit stood at 85% while the others' stood at 58%): this one rests, the next one is asked.
        val thisModelSpent = got.code == TOO_MANY && (provider.mixed || provider.home)
        // "Overloaded" and its like are about the one model: the service's next one is usually fine (Kilo, Dec 18:
        // one model answered 503 for a minute while the others answered). Not so when the laptop's Claude ran
        // out of time: its next model would take as long again.
        val modelDown = got.code in 500..599 && !(provider.home && got.code == TOOK_TOO_LONG)
        val words = when {
            // His own laptop says what is wrong in its own words.
            provider.home && got.said != null -> "says: " + got.said.trimEnd('.')
            provider.home && got.code == 0 -> "could not be reached: the laptop is off, or this phone is neither on the home Wi-Fi nor on the cable"
            provider.home && got.code == BAD_KEY -> "does not know this phone's link any more: link it again from the laptop"
            notAllowed -> "does not allow $model here"
            thisModelSpent -> "is out of its allowance for $model"
            modelDown -> "could not answer with $model just now (${got.code})"
            got.code == BAD_KEY -> "refused its key"
            // The service no longer has this model, or will not take the request for it.
            got.code in NOT_THIS_MODEL -> "no longer takes $model"
            got.code in SPENT -> "is out of its allowance"
            got.code == 0 -> "could not be reached"
            else -> "had a problem of its own (${got.code})"
        }
        healths[provider] = Health(now(), false, words, model)
        // As long as the service asks for; ten minutes when it does not say.
        val rest = got.retryAfterSeconds?.let { (it * 1000).coerceIn(MIN_REST_MS, MAX_REST_MS) } ?: REST_MS
        return when {
            thisModelSpent -> false.also { modelRestingUntil[provider.name + " " + model] = now() + rest }
            notAllowed || modelDown || got.code in NOT_THIS_MODEL -> false
            got.code == BAD_KEY -> true.also { refused += provider }
            got.code in SPENT -> true.also { restingUntil[provider] = now() + rest }
            // Not at home: looked for again in a minute, not before every step of a job.
            got.code == 0 && provider.home -> true.also { restingUntil[provider] = now() + HOME_REST_MS }
            else -> true
        }
    }

    /**
     * One small live question to [provider], for its "Test" button: whether the key works and its
     * model answers. It goes out even while the service rests. [model] null = its own first choices.
     */
    suspend fun check(provider: BrainProvider, model: String? = null): Health {
        val key = keyOf(provider) ?: return Health(
            now(), false,
            when {
                provider.keyless -> "is switched off (the no-account switch)"
                provider.home -> "is not linked to the laptop yet"
                else -> "has no key yet"
            },
        )
        val question = listOf(BrainMessage("user", "Reply with the single word: ok"))
        var last = Health(now(), false, "did not answer")
        for (candidate in (listOfNotNull(model) + provider.models.getValue(Purpose.QUICK)).distinct().take(CHECK_MODELS)) {
            val started = now()
            val got = attempt(provider, key, candidate, Purpose.QUICK, question, maxTokens = 64)
            note("brain check: ${provider.label}, $candidate: ${got.words} after ${now() - started} ms")
            when (got) {
                is Got.Text -> {
                    restingUntil.remove(provider)
                    refused.remove(provider)
                    return Health(now(), true, "answered in ${"%.1f".format(java.util.Locale.US, (now() - started) / 1000.0)} s", got.model ?: candidate).also { healths[provider] = it }
                }
                Got.Empty -> last = Health(now(), false, "answered with nothing", candidate)
                Got.Declined -> last = Health(now(), false, "declined a plain test question", candidate)
                is Got.Status -> {
                    val stop = held(provider, candidate, got)
                    last = healths[provider] ?: last
                    if (stop) return last
                }
            }
        }
        return last.also { healths[provider] = it }
    }

    /** The models [provider] lists right now, the ones worth offering first; null when it would not say. */
    suspend fun models(provider: BrainProvider): List<BrainModel>? {
        if (!provider.lists) return null
        val key = keyOf(provider) ?: return null
        val reply = call(provider, key, "/models", null)
        note("brain models: ${provider.label}: ${if (reply.code == 0) "no answer" else reply.code.toString()}")
        if (reply.code != 200) return null
        return BrainModels.offered(provider, BrainModels.parse(reply.body))
    }

    /** What a service at home says about itself, and where its laptop is on the home network today. */
    data class HomeStatus(val line: String?, val addresses: List<String>)

    /**
     * How a service at home is right now ("Signed in with your Claude plan. This week's usage is at 58%.");
     * null when the laptop cannot be reached or it is not linked. Nothing is asked of Claude.
     */
    suspend fun homeStatus(provider: BrainProvider): HomeStatus? {
        if (!provider.home) return null
        val key = keyOf(provider) ?: return null
        val reply = call(provider, key, "/status", null)
        note("brain status: ${provider.label}: ${if (reply.code == 0) "no answer" else reply.code.toString()}")
        return if (reply.code == 200) HomeStatus(BrainWire.line(reply.body), BrainWire.addresses(reply.body)) else null
    }

    suspend fun homeLine(provider: BrainProvider): String? = homeStatus(provider)?.line

    /** One request to [provider]: at its own address with its key, or over the link to cfg's laptop. */
    private suspend fun call(provider: BrainProvider, key: String, path: String, body: String?): HttpReply =
        if (provider.home) home?.send(key, path, body) ?: HttpReply(0, "") else http.send(base(provider, key) + path, headers(provider, key), body)

    private fun headers(provider: BrainProvider, key: String): Map<String, String> = when {
        provider.wire == Wire.CLAUDE -> ClaudeWire.headers(key)
        key.isEmpty() -> emptyMap()
        ACCOUNT in provider.baseUrl -> mapOf("Authorization" to "Bearer ${key.substringAfter(':').trim()}")
        else -> mapOf("Authorization" to "Bearer $key")
    }

    /** The service's address; where it holds an account's id (Cloudflare), that is the first half of the key. */
    private fun base(provider: BrainProvider, key: String): String =
        provider.baseUrl.replace(ACCOUNT, key.substringBefore(':').trim())

    private sealed interface Got {
        val words: String

        /** [model]: who really answered, when the service says (a gateway's own pick, Claude's stand-in). */
        data class Text(val text: String, val model: String?) : Got { override val words get() = "200" }
        data object Empty : Got { override val words get() = "200 but empty" }
        data object Declined : Got { override val words get() = "200 but declined" }
        /** [said]: what a service at home says is wrong, in its own words. */
        data class Status(val code: Int, val retryAfterSeconds: Long?, val said: String? = null) : Got {
            override val words get() = if (code == 0) "no answer" else code.toString()
        }
    }

    private suspend fun attempt(provider: BrainProvider, key: String, model: String, purpose: Purpose, messages: List<BrainMessage>, maxTokens: Int): Got =
        when (provider.wire) {
            Wire.CHAT -> chat(provider, key, model, purpose, messages, maxTokens)
            Wire.CLAUDE -> claude(provider, key, model, purpose, messages)
        }

    private suspend fun chat(provider: BrainProvider, key: String, model: String, purpose: Purpose, messages: List<BrainMessage>, maxTokens: Int): Got {
        // A key that should be two things and is one cannot be right.
        if (ACCOUNT in provider.baseUrl && ':' !in key) return Got.Status(BAD_KEY, null)
        var room = maxOf(maxTokens, MIN_TOKENS)
        var lean = false
        // cfg's plan takes a hint on how hard to think: a quick step is not worth much of its usage.
        val effort = if (provider.home) (if (purpose == Purpose.QUICK) "low" else "medium") else null
        // An answer that stopped at its limit, kept in case asking again does not go better.
        var cutShort: Got.Text? = null
        repeat(3) {
            val reply = call(provider, key, "/chat/completions", BrainWire.request(model, messages, room, lean, effort))
            when {
                reply.code == 200 -> {
                    val text = BrainWire.answer(reply.body)?.let { Got.Text(it, BrainWire.servedBy(reply.body)?.takeIf { served -> served != model }) }
                    val ranOut = BrainWire.ranOut(reply.body)
                    if (text != null && !ranOut) return text
                    // A model that thinks first spent its limit on that: nothing written (N30, Dec 18: "200 but empty"),
                    // or an answer that stops in the middle of a sentence (the same day: "... unlocking via O").
                    // Once more, with room; what there was of the answer is better than nothing if that fails.
                    if (!ranOut || room >= ROOMY) return text ?: cutShort ?: Got.Empty
                    cutShort = text ?: cutShort
                    note("brain: ${provider.label}, $model: stopped at its limit of $room, asking again with $ROOMY")
                    room = ROOMY
                }
                // It refuses a setting it has no use for: once more without.
                reply.code == 400 && !lean && BrainWire.wantsLean(reply.body) -> lean = true
                // The words of cfg's own program on his laptop can be shown; another service's are not.
                else -> return cutShort ?: Got.Status(reply.code, reply.retryAfterSeconds, if (provider.home) BrainWire.error(reply.body)?.take(SAID_MAX) else null)
            }
        }
        return cutShort ?: Got.Empty
    }

    private suspend fun claude(provider: BrainProvider, key: String, model: String, purpose: Purpose, messages: List<BrainMessage>): Got {
        var plain = false
        repeat(2) {
            val reply = http.send(provider.baseUrl + "/messages", ClaudeWire.headers(key, model, plain), ClaudeWire.request(model, messages, purpose, plain))
            when {
                reply.code == 200 -> {
                    val read = ClaudeWire.read(reply.body)
                    return when {
                        read.declined -> Got.Declined
                        read.text != null -> Got.Text(read.text, read.model?.takeIf { it != model })
                        else -> Got.Empty
                    }
                }
                // An older model takes no effort setting and has no stand-in: once more, plain.
                reply.code == 400 && !plain -> plain = true
                else -> return Got.Status(reply.code, reply.retryAfterSeconds)
            }
        }
        return Got.Status(400, null)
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

    /** The key to send: the saved one, an empty one for a service that needs none (when allowed), or null. */
    private suspend fun keyOf(provider: BrainProvider): String? =
        if (provider.keyless) "".takeIf { keyless() } else key(provider)?.trim()?.takeIf { it.isNotEmpty() }

    companion object {
        /** How long a service that is out of its allowance is left alone when it does not say how long. */
        const val REST_MS = 10 * 60 * 1000L
        private const val MIN_REST_MS = 5_000L
        private const val MAX_REST_MS = 60 * 60 * 1000L

        /** The least room an answer gets: a model that thinks first needs some before it writes. */
        private const val MIN_TOKENS = 800

        /** The room for the second try when the first ran out while thinking. */
        private const val ROOMY = 6_000

        /** How many of a service's models a test tries. */
        private const val CHECK_MODELS = 3

        private val NOT_THIS_MODEL = setOf(400, 404, 422)
        private const val BAD_KEY = 401
        private const val NOT_ALLOWED = 403
        private const val TOO_MANY = 429
        private val SPENT = setOf(402, TOO_MANY)

        /** The laptop's Claude service gave up waiting for Claude. */
        private const val TOOK_TOO_LONG = 504

        /** How long the laptop is left alone after it could not be reached. */
        const val HOME_REST_MS = 60_000L
        private const val SAID_MAX = 200

        /** Stands in a service's address for the account id that is part of its key. */
        private const val ACCOUNT = "{account}"
    }
}
