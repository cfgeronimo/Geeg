package app.geeg.laptop

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import app.geeg.keys.ApiKey
import app.geeg.keys.FakeCipher
import app.geeg.providers.ChatClient
import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import app.geeg.providers.ProviderResult
import app.geeg.router.KeySource
import app.geeg.router.ModelSource
import app.geeg.router.RoutePolicy
import java.io.File
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** Dec 16, cfg: connect the N30 to the Geeg Laptop app. Off by default; the token stays encrypted. */
@RunWith(RobolectricTestRunner::class)
class LaptopHandoffTest {

    private val context: Context = ApplicationProvider.getApplicationContext()
    private val prefs = context.getSharedPreferences("test_laptop_link", Context.MODE_PRIVATE)
    private val store = LaptopLinkStore(prefs, FakeCipher())
    private fun ask(text: String) = listOf(ChatMessage(ChatMessage.Role.USER, text))

    @Test
    fun theSwitchIsOffByDefaultAndOffMeansPhoneOnly() {
        assertFalse(app.geeg.assist.AssistSettings().laptopHandoff)
        val policy = RoutePolicy.switching { false }
        assertEquals(listOf(Provider.ON_PHONE), policy.order(ask("Draft an email to my landlord about the heating"), null))
    }

    @Test
    fun onQuickWorkStaysOnThePhoneAndHarderWorkGoesToTheLaptopNeverPaid() {
        val policy = RoutePolicy.switching { true }
        assertEquals(listOf(Provider.ON_PHONE, Provider.LAPTOP), policy.order(ask("play Hey Jude"), null))
        assertEquals(listOf(Provider.LAPTOP, Provider.ON_PHONE), policy.order(ask("Draft an email to my landlord about the heating"), null))
        assertEquals(listOf(Provider.CLAUDE, Provider.ON_PHONE, Provider.LAPTOP), policy.order(ask("hi"), Provider.CLAUDE))
        Provider.cloud.forEach { paid -> assertFalse(paid in policy.order(ask("Summarise this long report"), null)) }
    }

    @Test
    fun theTokenIsStoredEncryptedAndBadLinksAreRefused() {
        assertTrue(store.set("http://192.168.1.7:8770/", "  secret-token  "))
        assertEquals("http://192.168.1.7:8770", store.get()?.url)
        assertEquals("secret-token", store.get()?.token?.value)
        assertFalse(prefs.all.values.any { it.toString().contains("secret-token") })
        assertFalse(store.toString().contains("secret"))
        assertFalse(store.set("ftp://x", "t"))
        assertFalse(store.set("http://x", " "))
        // A fresh store reads it back.
        assertEquals("secret-token", LaptopLinkStore(prefs, FakeCipher()).get()?.token?.value)
        store.clear()
        assertNull(store.get())
    }

    @Test
    fun aLinkFileIsImportedOnceAndDeleted() {
        val file = File(context.filesDir, "laptop_link.json").apply { writeText("""{"url":"http://127.0.0.1:8770","token":"abc"}""") }
        assertTrue(store.importFrom(file))
        assertFalse(file.exists())
        assertEquals(LaptopLink("http://127.0.0.1:8770", ApiKey("abc")), store.get())
        assertFalse(store.importFrom(file))
        file.writeText("not json")
        assertFalse(store.importFrom(file))
        assertFalse(file.exists())
    }

    @Test
    fun withHandoffOnTheLaptopUsesTheLinkTokenUrlAndAutoModel() = runTest {
        var on = false
        store.set("http://192.168.1.7:8770", "phone-token")
        val handoff = Handoff(on = { on }, links = { store.get() })
        val keys = handoff.keys { ApiKey("old-hub-token") }
        val models = handoff.models { "qwen3.8-27b-abliterated" }
        val seen = mutableListOf<String>()
        val plain = object : ChatClient {
            override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey) =
                ProviderResult.Success("old", 0, 0, model).also { seen += "plain" }
        }
        val client = handoff.client(plain) { url ->
            object : ChatClient {
                override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey) =
                    ProviderResult.Success("new", 0, 0, model).also { seen += url }
            }
        }

        assertEquals("old-hub-token", keys.keyFor(Provider.LAPTOP)?.value)
        assertEquals("qwen3.8-27b-abliterated", models.modelFor(Provider.LAPTOP))
        client.complete("m", ask("x"), ApiKey("k"))

        on = true
        assertEquals("phone-token", keys.keyFor(Provider.LAPTOP)?.value)
        assertEquals("old-hub-token", keys.keyFor(Provider.CLAUDE)?.value)
        assertEquals(LaptopLink.AUTO_MODEL, models.modelFor(Provider.LAPTOP))
        assertEquals("qwen3.8-27b-abliterated", models.modelFor(Provider.ON_PHONE))
        client.complete("m", ask("x"), ApiKey("k"))

        store.clear()
        assertEquals("old-hub-token", keys.keyFor(Provider.LAPTOP)?.value)
        assertEquals(listOf("plain", "http://192.168.1.7:8770"), seen)
    }
}
