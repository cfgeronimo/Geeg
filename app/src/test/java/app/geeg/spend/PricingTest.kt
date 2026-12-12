package app.geeg.spend

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class PricingTest {

    private val claude = Pricing(inputMicrosPerMillion = 4_000_000, outputMicrosPerMillion = 20_000_000)

    @Test
    fun costIsInputPlusOutputAtTheirOwnPrices() {
        // 1,000 in at 4.00/M = 0.004 USD; 500 out at 20.00/M = 0.010 USD.
        assertEquals(14_000L, claude.costMicros(inputTokens = 1_000, outputTokens = 500))
    }

    @Test
    fun aMillionTokensCostsThePrice() {
        assertEquals(4_000_000L, claude.costMicros(1_000_000, 0))
        assertEquals(20_000_000L, claude.costMicros(0, 1_000_000))
    }

    @Test
    fun noTokensCostNothing() {
        assertEquals(0L, claude.costMicros(0, 0))
    }

    @Test
    fun aFractionOfAMicroDollarIsRoundedUp() {
        val cheap = Pricing(inputMicrosPerMillion = 300_000, outputMicrosPerMillion = 1_200_000)

        // 1 token at 0.30/M is 0.3 micro-dollars.
        assertEquals(1L, cheap.costMicros(1, 0))
        // 3 in + 1 out = 0.9 + 1.2 = 2.1 micro-dollars: rounded once, on the sum.
        assertEquals(3L, cheap.costMicros(3, 1))
        // 10 in = exactly 3 micro-dollars: nothing to round.
        assertEquals(3L, cheap.costMicros(10, 0))
    }

    @Test
    fun manySmallCallsAddUpWithoutDrift() {
        val total = (1..10_000).sumOf { claude.costMicros(inputTokens = 250, outputTokens = 50) }

        assertEquals(claude.costMicros(2_500_000, 500_000), total)
    }

    @Test
    fun overflowStopsAtTheLargestValue() {
        val huge = Pricing(Long.MAX_VALUE, Long.MAX_VALUE)

        assertEquals(Long.MAX_VALUE, huge.costMicros(2, 0))
        assertEquals(Long.MAX_VALUE, huge.costMicros(1, 1))
        assertEquals(Long.MAX_VALUE, claude.costMicros(Long.MAX_VALUE, Long.MAX_VALUE))
    }

    @Test
    fun negativeInputsAreRejected() {
        assertThrows(IllegalArgumentException::class.java) { claude.costMicros(-1, 0) }
        assertThrows(IllegalArgumentException::class.java) { claude.costMicros(0, -1) }
        assertThrows(IllegalArgumentException::class.java) { Pricing(-1, 0) }
        assertThrows(IllegalArgumentException::class.java) { Pricing(0, -1) }
    }
}
