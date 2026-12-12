package app.geeg.keys

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import app.geeg.providers.Provider
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class ApiKeyStoreTest {

    private val context: Context = ApplicationProvider.getApplicationContext()
    private val cipher = FakeCipher()
    private val store = ApiKeyStore(context, cipher)

    @Test
    fun emptyStoreHasNoKeys() {
        for (provider in Provider.entries) {
            assertFalse(store.has(provider))
            assertNull(store.get(provider))
        }
    }

    @Test
    fun savedKeyComesBack() {
        store.set(Provider.CLAUDE, ApiKey(FAKE_KEY))

        assertTrue(store.has(Provider.CLAUDE))
        assertEquals(FAKE_KEY, store.get(Provider.CLAUDE)?.value)
    }

    @Test
    fun savedKeySurvivesReopeningTheStore() {
        store.set(Provider.CLAUDE, ApiKey(FAKE_KEY))

        assertEquals(FAKE_KEY, ApiKeyStore(context, cipher).get(Provider.CLAUDE)?.value)
    }

    @Test
    fun keysAreKeptPerProvider() {
        store.set(Provider.CLAUDE, ApiKey(FAKE_KEY))
        store.set(Provider.DEEPSEEK, ApiKey(OTHER_FAKE_KEY))

        assertEquals(FAKE_KEY, store.get(Provider.CLAUDE)?.value)
        assertEquals(OTHER_FAKE_KEY, store.get(Provider.DEEPSEEK)?.value)
        assertFalse(store.has(Provider.CHATGPT))
    }

    @Test
    fun settingAgainReplacesTheKey() {
        store.set(Provider.CHATGPT, ApiKey(FAKE_KEY))
        store.set(Provider.CHATGPT, ApiKey(OTHER_FAKE_KEY))

        assertEquals(OTHER_FAKE_KEY, store.get(Provider.CHATGPT)?.value)
    }

    @Test
    fun clearRemovesOnlyThatProvider() {
        store.set(Provider.CLAUDE, ApiKey(FAKE_KEY))
        store.set(Provider.CHATGPT, ApiKey(OTHER_FAKE_KEY))

        store.clear(Provider.CLAUDE)

        assertFalse(store.has(Provider.CLAUDE))
        assertNull(store.get(Provider.CLAUDE))
        assertTrue(store.has(Provider.CHATGPT))
    }

    @Test
    fun plaintextIsNotWrittenToDisk() {
        store.set(Provider.CLAUDE, ApiKey(FAKE_KEY))

        val files = File(context.applicationInfo.dataDir).walk().filter { it.isFile }.toList()
        assertTrue("expected the key file on disk", files.any { it.name == "geeg_keys.xml" })
        for (file in files) {
            assertFalse("${file.name} holds the plaintext", file.readText().contains(FAKE_KEY))
        }
    }

    @Test
    fun lostCipherKeyBehavesAsNoKeyAndClearsTheEntry() {
        store.set(Provider.CLAUDE, ApiKey(FAKE_KEY))
        cipher.keyLost = true

        assertNull(store.get(Provider.CLAUDE))

        cipher.keyLost = false
        assertFalse(store.has(Provider.CLAUDE))
        assertTrue(storedEntries().isEmpty())
    }

    @Test
    fun damagedEntryBehavesAsNoKeyAndClearsTheEntry() {
        store.set(Provider.DEEPSEEK, ApiKey(FAKE_KEY))
        val prefs = context.getSharedPreferences("geeg_keys", Context.MODE_PRIVATE)
        prefs.edit().putString(Provider.DEEPSEEK.name, "not base64 !!").commit()

        assertFalse(store.has(Provider.DEEPSEEK))
        assertTrue(storedEntries().isEmpty())
    }

    private fun storedEntries(): Map<String, *> =
        context.getSharedPreferences("geeg_keys", Context.MODE_PRIVATE).all

    private companion object {
        const val FAKE_KEY = "sk-test-FAKE-0000"
        const val OTHER_FAKE_KEY = "sk-test-FAKE-1111"
    }
}
