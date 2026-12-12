package app.geeg.spend

/** Prices of one provider's model, in micro-dollars per million tokens (so 4.00 USD is 4_000_000). */
data class Pricing(val inputMicrosPerMillion: Long, val outputMicrosPerMillion: Long) {

    init {
        require(inputMicrosPerMillion >= 0 && outputMicrosPerMillion >= 0) {
            "prices must not be negative"
        }
    }

    /**
     * Cost of one call in micro-dollars. A fraction of a micro-dollar is rounded up, so the counter
     * never under-reports. A result too large for a Long becomes Long.MAX_VALUE.
     */
    fun costMicros(inputTokens: Long, outputTokens: Long): Long {
        require(inputTokens >= 0 && outputTokens >= 0) { "token counts must not be negative" }
        return try {
            val total = Math.addExact(
                Math.multiplyExact(inputTokens, inputMicrosPerMillion),
                Math.multiplyExact(outputTokens, outputMicrosPerMillion),
            )
            val whole = total / TOKENS_PER_PRICE_UNIT
            if (total % TOKENS_PER_PRICE_UNIT == 0L) whole else whole + 1
        } catch (e: ArithmeticException) {
            Long.MAX_VALUE
        }
    }

    private companion object {
        const val TOKENS_PER_PRICE_UNIT = 1_000_000L
    }
}
