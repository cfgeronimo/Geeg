package app.geeg.commands

import app.geeg.keys.ApiKey
import app.geeg.providers.ChatClient
import app.geeg.providers.ChatMessage
import app.geeg.providers.HomeNetwork
import app.geeg.providers.Provider
import app.geeg.providers.ProviderResult
import app.geeg.router.ModelRouter
import app.geeg.router.RoutePolicy
import app.geeg.router.RouteResult
import app.geeg.router.SpendLedger
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** "play Hey Jude" → the phone model's CMD line → the laptop hub runs spotify-play. */
class CommandingRouterTest {

    private val hub = MockWebServer().apply { start() }
    private var answer = "CMD spotify.play Hey Jude"
    private var answeredBy = Provider.ON_PHONE
    private var onWifi = true

    private val models = ModelRouter(
        clients = Provider.entries.associateWith { provider ->
            object : ChatClient {
                override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey) =
                    if (provider == answeredBy) {
                        ProviderResult.Success(answer, 1, 1, model)
                    } else {
                        ProviderResult.Failure(ProviderResult.Failure.Kind.UNAVAILABLE, "no")
                    }
            }
        },
        keys = { ApiKey("hub-token-123") },
        models = { it.name },
        spend = object : SpendLedger {
            override suspend fun allows(provider: Provider) = true
            override suspend fun record(provider: Provider, inputTokens: Long, outputTokens: Long) = Unit
        },
        policy = RoutePolicy.PhoneFirst,
    )

    private val router = CommandingRouter(
        models,
        HubCommandRunner(
            network = HomeNetwork { onWifi },
            token = { ApiKey("hub-token-123") },
            hubUrl = hub.url("").toString().trimEnd('/'),
            io = Dispatchers.IO,
        ),
    )

    @After
    fun stop() = hub.shutdown()

    private suspend fun send(text: String) =
        router.send(listOf(ChatMessage(ChatMessage.Role.USER, text))) as RouteResult.Answered

    @Test
    fun aSongRequestRunsTheFixedSpotifyCommandOnTheLaptop() = runTest {
        hub.enqueue(MockResponse().setBody("""{"ok":true,"output":"playing"}"""))

        val result = send("play Hey Jude")

        assertEquals("Playing “Hey Jude” on Spotify.", result.text)
        val request = hub.takeRequest()
        assertEquals("/commands", request.path)
        assertEquals("Bearer hub-token-123", request.getHeader("Authorization"))
        assertEquals("""{"name":"spotify.play","arg":"Hey Jude"}""", request.body.readUtf8())
    }

    @Test
    fun aToolProblemIsShownInPlainWords() = runTest {
        hub.enqueue(MockResponse().setBody("""{"ok":false,"error":"Spotify is not open on the iPhone."}"""))
        assertEquals("Spotify is not open on the iPhone.", send("play Hey Jude").text)
    }

    @Test
    fun awayFromHomeWiFiNothingIsSent() = runTest {
        onWifi = false
        assertTrue(send("play Hey Jude").text.contains("home Wi-Fi"))
        assertEquals(0, hub.requestCount)
    }

    @Test
    fun cloudAnswersAreNeverRunAsCommands() = runTest {
        answeredBy = Provider.CHATGPT
        assertEquals("CMD spotify.play Hey Jude", send("play Hey Jude").text)
        assertEquals(0, hub.requestCount)
    }

    @Test
    fun anOrdinaryAnswerIsLeftAlone() = runTest {
        answer = "Hey Jude is a 1968 Beatles song."
        assertEquals(answer, send("what is Hey Jude").text)
        assertEquals(0, hub.requestCount)
    }
}
