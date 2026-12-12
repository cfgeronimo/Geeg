package app.geeg.keys

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Test

class ApiKeyTest {

    @Test
    fun toStringIsRedacted() {
        val key = ApiKey(FAKE_KEY)

        assertEquals("ApiKey(redacted)", key.toString())
        assertFalse("$key and ${listOf(key)}".contains(FAKE_KEY))
    }

    @Test
    fun keysWithTheSameValueAreEqual() {
        assertEquals(ApiKey(FAKE_KEY), ApiKey(FAKE_KEY))
        assertEquals(ApiKey(FAKE_KEY).hashCode(), ApiKey(FAKE_KEY).hashCode())
    }

    @Test
    fun blankKeyIsRejected() {
        assertThrows(IllegalArgumentException::class.java) { ApiKey("  ") }
    }

    private companion object {
        const val FAKE_KEY = "sk-test-FAKE-0000"
    }
}
