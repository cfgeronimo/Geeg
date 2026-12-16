package app.geeg.tools

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ThinkingPolicyNumbersTest {
    private fun on(q: String) = ThinkingPolicy.decide(q, isToolOrCommand = false).on

    @Test fun priceAndPrimeChecksGetStepsHoweverShort() {
        // Swarm dry run, Dec 16: right per-item numbers, wrong pick; "is 57 prime" opened with "Yes".
        assertTrue(on("is 57 prime"))
        assertTrue(on("which is cheaper per ounce, 12 oz for \$3 or 20 oz for \$4.50?"))
        assertTrue(on("which is the better deal"))
        assertTrue(on("20% off then 10% tax, what do I pay?"))
    }

    @Test fun smallTalkAndCallsStayFast() {
        assertFalse(on("hi"))
        assertFalse(on("what time is it"))
        assertFalse(ThinkingPolicy.decide("is 57 prime", isToolOrCommand = false, inCall = true).on)
    }
}
