package app.geeg.local

import app.geeg.keys.ApiKey
import app.geeg.providers.ChatMessage
import app.geeg.providers.HomeNetwork
import app.geeg.providers.LaptopClient
import app.geeg.providers.ProviderResult
import java.time.Duration
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

// org.json is a stub in plain unit tests; Robolectric gives the real one (as in MemorySyncTest).
@RunWith(RobolectricTestRunner::class)
class LaptopClientTest {

    private val hub = MockWebServer().apply { start() }
    private var onWifi = true
    private val messages = listOf(ChatMessage(ChatMessage.Role.USER, "plan my week"))

    private fun client(url: String = hub.url("").toString().trimEnd('/')) =
        LaptopClient(HomeNetwork { onWifi }, url, Duration.ofSeconds(1), Duration.ofSeconds(5))

    @After
    fun stop() = hub.shutdown()

    @Test
    fun answersThroughTheHubWithItsTokenAndTheCommandPrompt() = runTest {
        hub.enqueue(
            MockResponse().setBody(
                """{"id":"1","object":"chat.completion","created":1,"model":"q",""" +
                    """"choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":"Monday first."}}],""" +
                    """"usage":{"prompt_tokens":10,"completion_tokens":3,"total_tokens":13}}""",
            ),
        )
        val result = client().complete("qwen3.8-27b-abliterated", messages, ApiKey("hub-token-123"))

        assertEquals("Monday first.", (result as ProviderResult.Success).text)
        val request = hub.takeRequest()
        assertEquals("/v1/chat/completions", request.path)
        assertEquals("Bearer hub-token-123", request.getHeader("Authorization"))
        assertTrue(request.body.readUtf8().contains("CMD spotify.play"))
    }

    @Test
    fun offWifiTheLaptopIsNotTried() = runTest {
        onWifi = false
        val result = client().complete("q", messages, ApiKey("hub-token-123"))
        assertEquals(ProviderResult.Failure.Kind.UNAVAILABLE, (result as ProviderResult.Failure).kind)
        assertEquals(0, hub.requestCount)
    }

    @Test
    fun anUnreachableLaptopIsUnavailableNotANetworkError() = runTest {
        hub.shutdown()
        val result = client("http://127.0.0.1:9").complete("q", messages, ApiKey("hub-token-123"))
        assertEquals(ProviderResult.Failure.Kind.UNAVAILABLE, (result as ProviderResult.Failure).kind)
    }

    @Test
    fun theLaptopAppNamesTheModelThatReallyAnsweredAndUsbNeedsNoWifi() = runTest {
        hub.enqueue(
            MockResponse().setBody(
                """{"id":"1","object":"chat.completion","created":1,"model":"P2 qwen3.5-2b-q8",""" +
                    """"choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":"Done."}}]}""",
            ),
        )
        onWifi = false
        val usb = LaptopClient(HomeNetwork { onWifi }, hub.url("").toString().trimEnd('/'), Duration.ofSeconds(1), Duration.ofSeconds(5), allowOffWifi = true)
        val result = usb.complete("geeg-auto", messages, ApiKey("phone-token"))

        assertEquals("P2 qwen3.5-2b-q8", (result as ProviderResult.Success).model)
        assertEquals("Bearer phone-token", hub.takeRequest().getHeader("Authorization"))
    }

    @Test
    fun handOffsSayTheirKindAndDifficultyAndShowWhoCheckedTheAnswer() = runTest {
        hub.enqueue(
            MockResponse().setBody(
                """{"id":"1","object":"chat.completion","created":1,"model":"L1 qwen3.5-9b",""" +
                    """"choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":"Done."}}],""" +
                    """"geeg":{"by":"L1","checked_by":"Claude","pending":false}}""",
            ),
        )
        val result = client().complete("geeg-auto", listOf(ChatMessage(ChatMessage.Role.USER, "write a plan for the garage shelves")), ApiKey("phone-token"))

        assertEquals("L1 qwen3.5-9b, checked by Claude", (result as ProviderResult.Success).model)
        val body = org.json.JSONObject(hub.takeRequest().body.readUtf8()).getJSONObject("geeg")
        assertEquals("BIG_THINKING", body.getString("kind"))
        assertEquals(2, body.getInt("difficulty"))
        assertEquals(false, body.getBoolean("call"))
    }

    @Test
    fun otherModelsGetNoGeegField() = runTest {
        hub.enqueue(
            MockResponse().setBody(
                """{"id":"1","object":"chat.completion","created":1,"model":"q",""" +
                    """"choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":"Hi."}}]}""",
            ),
        )
        client().complete("qwen3.8-27b-abliterated", messages, ApiKey("hub-token-123"))
        assertTrue(!hub.takeRequest().body.readUtf8().contains("\"geeg\""))
    }

    @Test
    fun aBusyLaptopIsAskedOnceAndThePhoneMovesOn() = runTest {
        hub.enqueue(MockResponse().setResponseCode(503).setBody("""{"error":{"message":"geeg: the laptop is busy with a benchmark"}}"""))
        hub.enqueue(MockResponse().setResponseCode(503).setBody("""{"error":{"message":"geeg: the laptop is busy with a benchmark"}}"""))
        val result = client().complete("geeg-auto", messages, ApiKey("phone-token"))
        assertEquals(ProviderResult.Failure.Kind.SERVER, (result as ProviderResult.Failure).kind)
        assertEquals(1, hub.requestCount)
    }
}
