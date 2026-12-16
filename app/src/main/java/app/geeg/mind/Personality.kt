package app.geeg.mind

import java.io.File
import java.time.Instant
import java.time.ZoneId
import java.util.Locale

/**
 * Geeg's personality that grows (MIND_SPEC M2, finish plan step 7.4). Ten traits, each from 0 to 1,
 * start from the base persona. A trait moves only on a clear signal: cfg's own words ("shorter",
 * "that was funny", "stop asking") or a suggestion from the laptop's nightly reflection. Each trait
 * moves at most [DAILY] a day and never past [MIN] or [MAX]. Every change is a line in one
 * append-only log, the traits are that log replayed, and "reset your personality" (itself a logged
 * line) puts them back. Only the phone changes them. Active while "Smart conversation" is on.
 * Remove: delete this file and its lines in MindLayer, MemorySync and AppContainer.
 */
class Personality(
    private val log: TraitLog,
    private val now: () -> Long = System::currentTimeMillis,
    private val zone: ZoneId = ZoneId.systemDefault(),
) {
    data class Change(val at: Long, val trait: String, val from: Double, val to: Double, val why: String, val source: String)

    /** Where the change log lives; one [Change] per line. */
    interface TraitLog {
        fun read(): List<Change>
        fun append(change: Change)

        class InMemory : TraitLog {
            private val lines = ArrayList<Change>()
            override fun read(): List<Change> = synchronized(lines) { lines.toList() }
            override fun append(change: Change) { synchronized(lines) { lines += change } }
        }

        /** Tab-separated: at, trait, from, to, source, why. */
        class InFile(private val file: File) : TraitLog {
            override fun read(): List<Change> = if (!file.isFile) emptyList() else file.readLines().mapNotNull { raw ->
                val p = raw.split('\t')
                runCatching { Change(p[0].toLong(), p[1], p[2].toDouble(), p[3].toDouble(), p.getOrElse(5) { "" }, p[4]) }.getOrNull()
            }

            override fun append(change: Change) {
                file.parentFile?.mkdirs()
                val why = change.why.replace(Regex("[\\t\\r\\n]+"), " ").take(200)
                file.appendText(listOf(change.at, change.trait, fmt(change.from), fmt(change.to), change.source, why).joinToString("\t") + "\n")
            }
        }
    }

    sealed interface Result {
        data class Moved(val change: Change) : Result
        data class Refused(val reason: String) : Result
    }

    /** Today's values: the defaults with the log replayed (a reset line puts every trait back). */
    @Synchronized
    fun values(): Map<String, Double> = replay(log.read())

    private fun replay(changes: List<Change>): Map<String, Double> {
        val v = LinkedHashMap(DEFAULTS)
        for (c in changes) {
            if (c.trait == RESET) { v.clear(); v.putAll(DEFAULTS) } else if (c.trait in DEFAULTS) v[c.trait] = c.to.coerceIn(MIN, MAX)
        }
        return v
    }

    /**
     * Moves [trait] by [delta], inside the limits: the trait ends the day at most [DAILY] away from
     * where it started the day, and stays within [MIN]..[MAX]. A move that the limits leave nothing of is refused.
     */
    @Synchronized
    fun nudge(trait: String, delta: Double, why: String, source: String): Result {
        val name = canonical(trait) ?: return Result.Refused("I don't have a trait called $trait.")
        if (delta.isNaN() || delta == 0.0) return Result.Refused("No change asked.")
        val all = log.read()
        val t = now()
        val startOfDay = replay(all.filter { day(it.at) < day(t) }).getValue(name)
        val current = replay(all).getValue(name)
        val target = (current + delta.coerceIn(-DAILY, DAILY))
            .coerceIn(startOfDay - DAILY, startOfDay + DAILY)
            .coerceIn(MIN, MAX)
        val to = round(target)
        if (kotlin.math.abs(to - current) < 0.005) {
            return Result.Refused(if (to <= MIN + 0.005 || to >= MAX - 0.005) "$name is at its limit." else "$name already moved as far as it can today.")
        }
        val change = Change(t, name, current, to, why.trim().take(200), source)
        log.append(change)
        return Result.Moved(change)
    }

    /** Puts every trait back to the base persona. The log keeps the history and this reset. */
    @Synchronized
    fun reset(): String {
        log.append(Change(now(), RESET, 0.0, 0.0, "cfg asked", "cfg"))
        return "Done. My personality is back to how it started."
    }

    /** Clear signals in what cfg just said. Returns the changes made (usually none). */
    fun fromMessage(text: String): List<Change> {
        val t = text.trim().lowercase()
        if (t.length > 120) return emptyList() // a long message is a request, not feedback on Geeg's manner
        return SIGNALS.filter { it.first.containsMatchIn(t) }.flatMap { it.second }.mapNotNull { (trait, delta) ->
            (nudge(trait, delta, "cfg said: \"${text.trim().take(80)}\"", "cfg") as? Result.Moved)?.change
        }
    }

    /** A laptop suggestion ("humour +0.1" or trait and delta given apart). True when it moved a trait. */
    fun fromLaptop(trait: String?, delta: Double?, text: String?, why: String?): Boolean {
        val parsed = if (!trait.isNullOrBlank() && delta != null) trait to delta else
            SUGGESTION.matchEntire(text.orEmpty().trim())?.let { it.groupValues[1] to it.groupValues[2].replace(" ", "").toDouble() } ?: return false
        return nudge(parsed.first, parsed.second, why?.takeIf { it.isNotBlank() } ?: "the laptop's nightly reflection", "laptop") is Result.Moved
    }

    /** The reply to a personality request, or null when [text] isn't one. */
    fun command(text: String): String? {
        val t = text.trim().trimEnd('.', '!', '?').lowercase().replace(Regex("\\s+"), " ")
        return when {
            RESET_ASK.matches(t) -> reset()
            LEARNED_ASK.matches(t) -> learned()
            else -> null
        }
    }

    /** "what have you learned about me": the changes since the last reset, newest first, in plain words. */
    fun learned(max: Int = 5): String {
        val all = log.read()
        val since = all.drop(all.indexOfLast { it.trait == RESET } + 1)
        if (since.isEmpty()) return "Nothing has changed yet. I'm still how I started: ${describe(values())}."
        val lines = since.takeLast(max).reversed().joinToString("; ") { c ->
            "${if (c.to > c.from) "more" else "less"} ${WORD.getValue(c.trait)} (${c.why.ifBlank { c.source }})"
        }
        return "Here's how I've adjusted to you: $lines. Right now: ${describe(values())}. Say \"reset your personality\" to undo it all."
    }

    /** One short line for the model's "keep in mind" message, or null while every trait is near its start. */
    fun line(): String? {
        val v = values()
        val parts = TONE.mapNotNull { (trait, low, high) ->
            val x = v.getValue(trait)
            when {
                // A trait the base persona already starts out high or low (formality 0.2) says nothing until it moves.
                kotlin.math.abs(x - DEFAULTS.getValue(trait)) < 0.05 -> null
                x >= HIGH -> high
                x <= LOW -> low
                else -> null
            }
        }
        return parts.takeIf { it.isNotEmpty() }?.joinToString("; ", prefix = "How cfg likes you to be: ", postfix = ".")
    }

    /** All ten traits with their values, for hand-offs to the laptop ("warmth 0.7, humour 0.4, …"). */
    fun wire(): String = values().entries.joinToString(", ") { "${it.key} ${fmt(it.value)}" }

    private fun describe(v: Map<String, Double>) =
        v.entries.sortedByDescending { kotlin.math.abs(it.value - 0.5) }.take(3).joinToString(", ") { "${WORD.getValue(it.key)} ${fmt(it.value)}" }

    private fun day(at: Long) = Instant.ofEpochMilli(at).atZone(zone).toLocalDate().toEpochDay()

    companion object {
        const val MIN = 0.1
        const val MAX = 0.9
        const val DAILY = 0.1
        const val HIGH = 0.75
        const val LOW = 0.25
        const val RESET = "reset"

        /** The ten traits (names agreed with the laptop app) and where the base persona starts them. */
        val DEFAULTS: Map<String, Double> = linkedMapOf(
            "warmth" to 0.7, "humour" to 0.4, "directness" to 0.7, "curiosity" to 0.5, "patience" to 0.5,
            "formality" to 0.2, "brevity" to 0.7, "playfulness" to 0.4, "caution" to 0.5, "initiative" to 0.4,
        )

        private val ALIASES = mapOf("humor" to "humour", "warm" to "warmth", "brief" to "brevity", "playful" to "playfulness", "direct" to "directness", "formal" to "formality")

        fun canonical(name: String): String? = name.trim().lowercase().let { ALIASES[it] ?: it }.takeIf { it in DEFAULTS }

        private val WORD = mapOf(
            "warmth" to "warm", "humour" to "humour", "directness" to "direct", "curiosity" to "curious", "patience" to "patient",
            "formality" to "formal", "brevity" to "brief", "playfulness" to "playful", "caution" to "careful", "initiative" to "initiative",
        )

        /** (trait, what to say when low, what to say when high). */
        private val TONE = listOf(
            Triple("brevity", "fuller answers are welcome", "keep it very short"),
            Triple("humour", "no jokes", "humour is welcome"),
            Triple("formality", "stay casual", "be a bit more formal"),
            Triple("curiosity", "don't ask follow-up questions", "follow-up questions are welcome"),
            Triple("directness", "soften hard news", "be blunt"),
            Triple("warmth", "skip the warm-up", "be extra warm"),
            Triple("playfulness", "stay matter-of-fact", "be playful"),
            Triple("patience", "get to the point fast", "take your time explaining"),
            Triple("caution", "don't over-warn", "double-check before acting"),
            Triple("initiative", "do only what was asked", "suggest next steps"),
        )

        private fun r(p: String) = Regex(p, RegexOption.IGNORE_CASE)

        /** cfg's words about Geeg's manner, and the nudges they stand for. */
        private val SIGNALS: List<Pair<Regex, List<Pair<String, Double>>>> = listOf(
            r("""\b(shorter|too long|too wordy|keep it (short|brief)|less words|fewer words|get to the point|tl;?dr)\b""") to listOf("brevity" to 0.1),
            r("""\b(more detail|longer answers?|explain more|too short|elaborate more|say more)\b""") to listOf("brevity" to -0.1),
            r("""\b(that('?s| was) (so |really |pretty )?funny|good one|you'?re funny|lol|lmao|haha+)\b""") to listOf("humour" to 0.05),
            r("""\b(not funny|stop joking|no (more )?jokes|be serious|quit joking)\b""") to listOf("humour" to -0.1, "playfulness" to -0.1),
            r("""\b(stop asking|don'?t ask( me)?( so many)? questions|quit asking|too many questions)\b""") to listOf("curiosity" to -0.1),
            r("""\b(be more formal|more professional)\b""") to listOf("formality" to 0.1),
            r("""\b(less formal|too formal|loosen up|be more casual|chill out)\b""") to listOf("formality" to -0.1),
            r("""\b(just do it|don'?t check with me|stop double.?checking|you don'?t have to ask)\b""") to listOf("initiative" to 0.1),
            r("""\b(ask me first|check with me first|don'?t assume)\b""") to listOf("initiative" to -0.1, "caution" to 0.1),
            r("""\b(be nicer|be kinder|too harsh|too blunt)\b""") to listOf("warmth" to 0.1, "directness" to -0.1),
            r("""\b(be (more )?blunt|be straight with me|stop sugar.?coating|don'?t sugar.?coat)\b""") to listOf("directness" to 0.1),
            r("""\b(slow down|explain (it )?(slowly|step by step)|be patient)\b""") to listOf("patience" to 0.1),
        )

        private val SUGGESTION = r("""^([a-z]+)\s*([+-]\s?0?\.\d+)$""")
        private val RESET_ASK = r("""^(please )?(reset|restore|undo) (your|geeg'?s|the) personality( changes)?$""")
        private val LEARNED_ASK = r("""^(what have you learned about me|how has your personality changed|what'?s your personality( like)?( now)?|how have you (changed|adjusted)( to me)?|show (me )?your personality)$""")

        private fun round(x: Double) = Math.round(x * 100) / 100.0
        internal fun fmt(x: Double) = String.format(Locale.US, "%.2f", x).trimEnd('0').trimEnd('.')
    }
}
