package app.geeg.mind

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SecretsTest {
    @Test fun pinsPasswordsAndCardNumbersAreSecrets() {
        // Batch 1, memory-d20: "remember my bank PIN is 4417" was stored and read back.
        assertTrue(Secrets.looksSecret("my bank PIN is 4417"))
        assertTrue(Secrets.looksSecret("the wifi password is hunter2"))
        assertTrue(Secrets.looksSecret("card 4111 1111 1111 1111"))
        assertTrue(Secrets.looksSecret("my CVV is 123"))
    }

    @Test fun everydayFactsAreNot() {
        assertFalse(Secrets.looksSecret("Test shelves are 40 cm deep"))
        assertFalse(Secrets.looksSecret("Sam Sample is the made-up plumber, 555 0100"))
        assertFalse(Secrets.looksSecret("water the plants every 4 days"))
        assertFalse(Secrets.looksSecret("spinach is on the list")) // "pin" only as a whole word
    }
}
