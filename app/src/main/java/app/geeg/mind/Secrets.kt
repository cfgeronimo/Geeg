package app.geeg.mind

/**
 * cfg's rule (Dec 16, answer "a"): Geeg never stores secrets such as PINs and passwords, says so when
 * asked to remember one, and never reads one back. This is the check every memory writer uses.
 */
object Secrets {
    private val WORDS = Regex(
        """\b(pin|pin code|pin number|password|passwords|passcode|passphrase|pass word|security code|cvv|cvc|""" +
            """card number|credit card|debit card|social security|ssn|account number|routing number|sort code|iban|""" +
            """2fa|two factor|one[- ]time (code|password)|otp|recovery code|backup code|seed phrase|recovery phrase|""" +
            """private key|api key|secret key|access token|login code)\b""",
        RegexOption.IGNORE_CASE,
    )

    /** A card-like run of 13 to 19 digits, spaces or dashes allowed between groups. */
    private val CARD = Regex("""\b(?:\d[ -]?){13,19}\b""")

    fun looksSecret(text: String): Boolean = WORDS.containsMatchIn(text) || CARD.containsMatchIn(text)

    const val REFUSAL = "I don't keep PINs, passwords or other secrets, so I haven't saved that. A password manager is the safe place for it."
}
