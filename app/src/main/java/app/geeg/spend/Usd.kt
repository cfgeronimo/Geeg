package app.geeg.spend

/** Money is held as whole micro-dollars (millionths of a US dollar) in a Long, never as floating point. */
object Usd {
    const val MICROS_PER_DOLLAR = 1_000_000L

    private val amount = Regex("""(\d{1,9})(?:\.(\d{1,6}))?""")

    /**
     * Reads a plain amount such as "1", "0.30" or "4.000001". Returns null for anything else:
     * blank, negative, more than six decimals, or more than nine digits before the point.
     */
    fun parseMicros(text: String): Long? {
        val match = amount.matchEntire(text.trim()) ?: return null
        val dollars = match.groupValues[1].toLong()
        val fraction = match.groupValues[2].padEnd(6, '0').toLong()
        return dollars * MICROS_PER_DOLLAR + fraction
    }

    /** Writes an amount with at least two decimals and no needless zeros after them: 4.00, 0.30, 0.001234. */
    fun format(micros: Long): String {
        require(micros >= 0) { "amount must not be negative" }
        val dollars = micros / MICROS_PER_DOLLAR
        val fraction = (micros % MICROS_PER_DOLLAR).toString().padStart(6, '0')
        val decimals = fraction.trimEnd('0').padEnd(2, '0')
        return "$dollars.$decimals"
    }
}
