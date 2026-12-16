package app.geeg.tools

/**
 * cfg's rule (2026-12-15): thinking is off for commands, tool calls, chat and calls, and on only for
 * harder questions and research. [budget] caps the hidden reasoning, in tokens.
 */
object ThinkingPolicy {

    data class Thinking(val on: Boolean, val budget: Int, val reason: String)

    const val HARD_BUDGET = 256
    const val RESEARCH_BUDGET = 512
    const val THINK_HARD_BUDGET = 1024

    private val thinkHard = Regex("""\b(think (hard|carefully|it through)|take your time|reason it out)\b""", RegexOption.IGNORE_CASE)
    private val research = Regex("""\b(research|look into|find out everything|deep dive|compare (the )?sources)\b""", RegexOption.IGNORE_CASE)
    private val hard = Regex(
        """\b(why|how (does|do|did|would|could|can)|explain|prove|solve|compare|pros and cons|difference between|""" +
            """should i|which is better|step by step|calculate the|probability|what if|plan)\b""",
        RegexOption.IGNORE_CASE,
    )

    // Price and number checks the phone model got wrong in the swarm's dry run (Dec 16), however short.
    private val numberCheck = Regex(
        """\b(cheaper|better (deal|buy|value)|per (ounce|oz|item|unit|pound|lb|kg|litre|liter)|which costs|is \d+ (a )?prime( number)?|is it prime|\d+ ?(%|percent) (off|discount|tax|tip|more|less|increase|decrease))\b""",
        RegexOption.IGNORE_CASE,
    )

    /** [isToolOrCommand] is true when the request went to a tool, a command or a live call. */
    fun decide(request: String, isToolOrCommand: Boolean, inCall: Boolean = false): Thinking = when {
        isToolOrCommand -> Thinking(false, 0, "tool or command")
        thinkHard.containsMatchIn(request) -> Thinking(true, THINK_HARD_BUDGET, "asked to think hard")
        research.containsMatchIn(request) -> Thinking(true, RESEARCH_BUDGET, "research")
        inCall -> Thinking(false, 0, "live call")
        numberCheck.containsMatchIn(request) -> Thinking(true, HARD_BUDGET, "price or number check")
        hard.containsMatchIn(request) && request.trim().split(Regex("""\s+""")).size >= 5 ->
            Thinking(true, HARD_BUDGET, "harder question")
        else -> Thinking(false, 0, "chat")
    }
}
