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

    @Test fun theConductorAndListeningOnOpenAreOffInGeegAndSavedLikeTheRest() = runBlocking {
        assertEquals(false, store.get().conductor)
        assertEquals(false, store.get().listenOnOpen)
        store.set(AssistSettings(conductor = true, listenOnOpen = true))
        assertEquals(AssistSettings(conductor = true, listenOnOpen = true), store.get())
    }

    @Test fun theGeegeeBuildStartsWithTheConductorAndItsHelpersOn() = runBlocking {
        val geegee = AssistSettingsStore(storage.dataStore, AssistSettings.GEEGEE)
        val s = geegee.get()
        assertEquals(AssistSettings.GEEGEE, s)
        assertEquals(listOf(true, true, true, true, true), listOf(s.conductor, s.listenOnOpen, s.phoneTools, s.smartConversation, s.projectsMemory))
        // Geegee stands on its own (cfg, Dec 18): the laptop hand-off is there but off until he switches it on.
        assertEquals(false, s.laptopHandoff)
        // The N30's Geeg app stays the memory master: a second copy of the memory never syncs from Geegee.
        assertEquals(false, s.memorySync)
        // A switch cfg turns off stays off, whatever the build's starting point.
        geegee.set(s.copy(listenOnOpen = false))
        assertEquals(false, geegee.get().listenOnOpen)
        assertEquals(true, geegee.get().conductor)
    }
}
