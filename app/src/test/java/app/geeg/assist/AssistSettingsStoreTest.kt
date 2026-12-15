package app.geeg.assist

import app.geeg.TestDataStore
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

class AssistSettingsStoreTest {
    @get:Rule val storage = TestDataStore()
    private val store by lazy { AssistSettingsStore(storage.dataStore) }

    @Test fun everythingIsOffByDefault() = runBlocking {
        assertEquals(AssistSettings(), store.get())
        assertEquals(false, store.get().shortSpokenReplies)
    }

    @Test fun switchesAreSavedAndReadBack() = runBlocking {
        val on = AssistSettings(true, true, true, true, true, true, true, true)
        store.set(on)
        assertEquals(on, store.get())
    }
}
