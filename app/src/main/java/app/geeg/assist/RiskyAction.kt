package app.geeg.assist

/**
 * Says whether a spoken request must be confirmed out loud before Geeg acts: calls, texts, mail,
 * deletes, money and installs (the "C" tier of the 2026-12-15 plan). Safe reads and media control
 * go straight through. Confirmation replies are read with [isYes] / [isNo]; anything else is a no.
 */
object RiskyAction {

    private val risky = Regex(
        """\b(call|ring|dial|text|sms|message|send|email|e-mail|mail|reply|delete|remove|erase|wipe|""" +
            """uninstall|install|pay|buy|purchase|order|transfer|venmo|paypal|post|tweet|factory reset)\b""",
        RegexOption.IGNORE_CASE,
    )
    private val yes = Regex("""^\s*(yes|yeah|yep|yup|sure|do it|go ahead|confirm|ok|okay|send it)\b""", RegexOption.IGNORE_CASE)
    private val no = Regex("""^\s*(no|nope|cancel|stop|don'?t|never ?mind|wait)\b""", RegexOption.IGNORE_CASE)

    fun needsConfirm(request: String): Boolean = risky.containsMatchIn(request)

    /** A clear yes only. Silence, mishearing or "yes but..." with a no word is not a yes. */
    fun isYes(reply: String): Boolean = yes.containsMatchIn(reply) && !no.containsMatchIn(reply) &&
        !Regex("""\b(no|don'?t|cancel|wait)\b""", RegexOption.IGNORE_CASE).containsMatchIn(reply)

    fun isNo(reply: String): Boolean = !isYes(reply)

    /** "no", "yes, no wait", "cancel that", "hold on, don't"...: an answer to the question, not a new request. */
    fun soundsLikeAnAnswer(reply: String): Boolean = yes.containsMatchIn(reply) || no.containsMatchIn(reply) ||
        Regex("""\b(no|don'?t|cancel|wait)\b""", RegexOption.IGNORE_CASE).containsMatchIn(reply)

    /** A short spoken check that repeats what Geeg heard, so a mishearing is caught. */
    fun confirmPrompt(request: String): String = "Just to check: ${QueryRewriter.clean(request)}. Yes or no?"
}
