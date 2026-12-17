package app.geeg.assist

/**
 * Decides, from the words alone and before any model call, whether a question needs the web.
 * Research (2025–26 adaptive-retrieval papers) found cheap checks like these do about as well as
 * costly ones, and skipping needless searches saves time, data and battery.
 *
 * Order: an explicit ask wins; then things that change (prices, weather, news, scores, "today");
 * otherwise the model answers, and [needsSearchAfter] can still send it to the web if the model
 * says it does not know.
 */
object SearchGate {

    enum class Decision { MODEL, WEB }

    /** How long an answer stays fresh, used by [AnswerCache]. */
    enum class Freshness(val ttlMillis: Long) {
        LIVE(5 * MINUTE),        // scores, traffic, "right now"
        HOURLY(30 * MINUTE),     // weather, news, prices
        DAILY(24 * HOUR),        // opening hours, schedules, "this week"
        STABLE(7 * 24 * HOUR),   // facts, definitions, how-to
    }

    data class Verdict(val decision: Decision, val freshness: Freshness, val reason: String)

    private val explicit = Regex(
        """\b(search|google|look (it |that |this )?up|check online|on the web|online|latest|sources?)\b""",
        RegexOption.IGNORE_CASE,
    )
    private val live = Regex(
        """\b(right now|live|score|scores|traffic|currently|at the moment)\b""",
        RegexOption.IGNORE_CASE,
    )
    private val hourly = Regex(
        """\b(weather|forecast|rain|temperature|news|headlines?|price|prices|stock|stocks|""" +
            """bitcoin|crypto|exchange rate|today|tonight|this morning|happening)\b""",
        RegexOption.IGNORE_CASE,
    )
    private val daily = Regex(
        """\b(open|opening hours|hours|schedule|release date|this week|tomorrow|""" +
            """who won|winner|election|recent|recently|new|update|version)\b""",
        RegexOption.IGNORE_CASE,
    )

    /** A year at or after this one asks about something the model may not have seen. */
    const val RECENT_YEAR = 2026
    private val year = Regex("""\b(20\d\d)\b""")

    private val unsure = Regex(
        """\b(i don'?t know|i'?m not sure|i am not sure|not certain|as of my (last )?(training|knowledge)|""" +
            """i (can'?t|cannot|do not|don'?t) (browse|access|check)|no (real-?time|current) (data|information))""",
        RegexOption.IGNORE_CASE,
    )

    fun decide(question: String): Verdict {
        val q = question.trim()
        val recentYear = year.findAll(q).any { it.value.toInt() >= RECENT_YEAR }
        return when {
            live.containsMatchIn(q) -> Verdict(Decision.WEB, Freshness.LIVE, "live data")
            explicit.containsMatchIn(q) -> Verdict(Decision.WEB, freshnessOf(q), "asked to search")
            hourly.containsMatchIn(q) -> Verdict(Decision.WEB, Freshness.HOURLY, "changes during the day")
            daily.containsMatchIn(q) || recentYear -> Verdict(Decision.WEB, Freshness.DAILY, "may be newer than the model")
            else -> Verdict(Decision.MODEL, Freshness.STABLE, "model knows this kind of thing")
        }
    }

    /** True when the model's own answer admits it does not know, so one web search is worth it. */
    fun needsSearchAfter(modelAnswer: String): Boolean = unsure.containsMatchIn(modelAnswer)

    private fun freshnessOf(q: String): Freshness = when {
        hourly.containsMatchIn(q) -> Freshness.HOURLY
        daily.containsMatchIn(q) -> Freshness.DAILY
        else -> Freshness.DAILY
    }
}

private const val MINUTE = 60_000L
private const val HOUR = 60 * MINUTE
