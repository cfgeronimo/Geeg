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

    private fun answering(up: Set<String>, seen: MutableList<String>) = { url: String ->
        object : ChatClient {
            override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult {
                seen += url
                return if (url in up) ProviderResult.Success("ok", 0, 0, "P5 qwen")
                else ProviderResult.Failure(ProviderResult.Failure.Kind.UNAVAILABLE, "Could not reach the laptop")
            }
        }
    }

    private val noPlain = object : ChatClient {
        override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult =
            error("old client must not be used")
    }

    @Test
    fun whenWifiDropsItSwitchesToUsbAndStartsThereNextTime() = runTest {
        store.set("http://192.168.1.7:8770", "t")
        val waits = mutableListOf<Long>()
        val handoff = Handoff(on = { true }, links = { store.get() }, pause = { waits += it })
        val seen = mutableListOf<String>()
        val client = handoff.client(noPlain, answering(setOf(Handoff.USB_URL), seen))

        assertTrue(client.complete("geeg-auto", ask("x"), ApiKey("t")) is ProviderResult.Success)
        assertEquals(LinkState.USB, handoff.state.value)
        seen.clear()
        client.complete("geeg-auto", ask("x"), ApiKey("t"))
        assertEquals(listOf(Handoff.USB_URL), seen)
        assertTrue(waits.isEmpty())
    }

    @Test
    fun aBriefDropIsRetriedThenAKnownOutageFallsBackAtOnce() = runTest {
        store.set("http://192.168.1.7:8770", "t")
        val waits = mutableListOf<Long>()
        val up = mutableSetOf<String>()
        val handoff = Handoff(on = { true }, links = { store.get() }, pause = { waits += it; up += "http://192.168.1.7:8770" })
        val seen = mutableListOf<String>()
        val client = handoff.client(noPlain, answering(up, seen))

        // The laptop restarts: the first pass fails, the retry after a short wait gets through.
        assertTrue(client.complete("geeg-auto", ask("x"), ApiKey("t")) is ProviderResult.Success)
        assertEquals(listOf(1_000L), waits)
        assertEquals(LinkState.WIFI, handoff.state.value)

        // Fully down: retries, then the router's phone fallback; next time one quick pass only.
        val down = Handoff(on = { true }, links = { store.get() }, pause = { waits += it })
        val downClient = down.client(noPlain, answering(emptySet(), seen))
        waits.clear()
        assertTrue(downClient.complete("geeg-auto", ask("x"), ApiKey("t")) is ProviderResult.Failure)
        assertEquals(listOf(1_000L, 3_000L), waits)
        assertEquals(LinkState.RECONNECTING, down.state.value)
        waits.clear()
        downClient.complete("geeg-auto", ask("x"), ApiKey("t"))
        assertTrue(waits.isEmpty())
    }

    @Test
    fun aKnownOutageAsksTheQuickProbeInsteadOfWaitingOnTheLaptop() = runTest {
        store.set("http://192.168.1.7:8770", "t")
        val probed = mutableListOf<String>()
        val open = mutableSetOf<String>()
        val handoff = Handoff(on = { true }, links = { store.get() }, pause = {}, probe = { probed += it; it in open })
        val seen = mutableListOf<String>()
        val up = mutableSetOf<String>()
        val client = handoff.client(noPlain, answering(up, seen))

        // Goes down: the full retries run once (the probe is not used while it was last seen up).
        assertTrue(client.complete("geeg-auto", ask("x"), ApiKey("t")) is ProviderResult.Failure)
        assertTrue(probed.isEmpty())
        assertEquals(LinkState.RECONNECTING, handoff.state.value)

        // Known down and nothing answers the probe: the phone answers without any laptop call.
        seen.clear()
        val failed = client.complete("geeg-auto", ask("x"), ApiKey("t"))
        assertEquals(ProviderResult.Failure.Kind.UNAVAILABLE, (failed as ProviderResult.Failure).kind)
        assertTrue(seen.isEmpty())
        assertEquals(listOf("http://192.168.1.7:8770", Handoff.USB_URL), probed)

        // Back over USB: only the route that answers the probe is asked.
        open += Handoff.USB_URL
        up += Handoff.USB_URL
        assertTrue(client.complete("geeg-auto", ask("x"), ApiKey("t")) is ProviderResult.Success)
        assertEquals(listOf(Handoff.USB_URL), seen)
        assertEquals(LinkState.USB, handoff.state.value)
    }

    @Test
    fun theWatcherFindsTheLaptopAgainAndShowsTheRoute() = runTest {
        store.set("http://192.168.1.7:8770", "t")
        var on = true
        var rounds = 0
        val reachable = mutableSetOf<String>()
        val states = mutableListOf<LinkState>()
        val handoff = Handoff(on = { on }, links = { store.get() }, pause = {
            states += handoffState!!.value
            rounds++
            when (rounds) {
                1 -> reachable += Handoff.USB_URL
                2 -> reachable += "http://192.168.1.7:8770"
                3 -> on = false
                else -> throw kotlinx.coroutines.CancellationException("done")
            }
        })
        handoffState = handoff.state
        try { handoff.watch({ it in reachable }) } catch (e: kotlinx.coroutines.CancellationException) { }
        assertEquals(listOf(LinkState.RECONNECTING, LinkState.USB, LinkState.USB, LinkState.OFF), states)
    }

    private var handoffState: kotlinx.coroutines.flow.StateFlow<LinkState>? = null
}
