package app.geeg.spend

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test

class UsdTest {

    @Test
    fun parsesPlainAmounts() {
        assertEquals(1_000_000L, Usd.parseMicros("1"))
        assertEquals(1_000_000L, Usd.parseMicros("1.00"))
        assertEquals(300_000L, Usd.parseMicros("0.3"))
        assertEquals(0L, Usd.parseMicros("0"))
        assertEquals(4_000_001L, Usd.parseMicros(" 4.000001 "))
        assertEquals(999_999_999_999_999L, Usd.parseMicros("999999999.999999"))
    }

    @Test
    fun tenthsDoNotDrift() {
        val sum = Usd.parseMicros("0.1")!! + Usd.parseMicros("0.2")!!

        assertEquals(Usd.parseMicros("0.3"), sum)
    }

    @Test
    fun rejectsEverythingElse() {
        for (text in listOf("", "   ", "-1", "+1", "1.", ".5", "1,50", "abc", "1e3", "0.0000001", "1234567890", "NaN")) {
            assertNull("\"$text\" should be invalid", Usd.parseMicros(text))
        }
    }

    @Test
    fun formatsWithAtLeastTwoDecimals() {
        assertEquals("0.00", Usd.format(0))
        assertEquals("4.00", Usd.format(4_000_000))
        assertEquals("0.30", Usd.format(300_000))
        assertEquals("0.001234", Usd.format(1_234))
        assertEquals("12.345", Usd.format(12_345_000))
    }

    @Test
    fun formatAndParseRoundTrip() {
        for (micros in listOf(0L, 1L, 99L, 1_200_000L, 999_999_999_999_999L)) {
            assertEquals(micros, Usd.parseMicros(Usd.format(micros)))
        }
    }

    @Test
    fun formatRejectsNegativeAmounts() {
        assertThrows(IllegalArgumentException::class.java) { Usd.format(-1) }
    }
}
