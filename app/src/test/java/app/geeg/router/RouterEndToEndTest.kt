package app.geeg.router

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import app.geeg.TestDataStore
import app.geeg.keys.ApiKey
import app.geeg.keys.ApiKeyStore
import app.geeg.keys.FakeCipher
import app.geeg.providers.ChatGptClient
import app.geeg.providers.ChatMessage
import app.geeg.providers.ClaudeClient
import app.geeg.providers.DeepSeekClient
import app.geeg.providers.Provider
import app.geeg.router.Attempt.Outcome
import app.geeg.settings.SettingsStore
import app.geeg.spend.MutableClock
import app.geeg.spend.SpendGuard
import app.geeg.spend.SpendStore
import java.time.ZoneId
import java.time.ZonedDateTime
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** The real clients, stores and router together; only the three provider hosts are local mock servers. */
@RunWith(RobolectricTestRunner::class)
class RouterEndToEndTest {

    @get:Rule
    val settingsStorage = TestDataStore()

    @get:Rule
    val spendStorage = TestDataStore()

    private val claudeServer = MockWebServer()
    private val chatGptServer = MockWebServer()
    private val deepSeekServer = MockWebServer()

    private val context: Context = ApplicationProvider.getApplicationContext()
    private val keyStore = ApiKeyStore(context, FakeCipher())
    private val clock = MutableClock(ZonedDateTime.of(2026, 12, 12, 12, 0, 0, 0, ZoneId.of("Europe/Amsterdam")))
    private val settings by lazy { SettingsStore(settingsStorage.dataStore) }
    private val spend by lazy { SpendStore(spendStorage.dataStore, clock) }

    private val router by lazy {
        ModelRouter(
            clients = mapOf(
                Provider.CLAUDE to ClaudeClient(rootOf(claudeServer)),
                Provider.CHATGPT to ChatGptClient(rootOf(chatGptServer) + "/v1"),
                Provider.DEEPSEEK to DeepSeekClient(rootOf(deepSeekServer)),
            ),
            keys = StoredKeys(keyStore),
            models = StoredModels(settings),
            spend = GuardedSpend(SpendGuard(settings, spend)),
        )
    }

    @Before
    fun start() {
        for (server in listOf(claudeServer, chatGptServer, deepSeekServer)) server.start()
        keyStore.set(Provider.CLAUDE, ApiKey("sk-test-FAKE-0000"))
        keyStore.set(Provider.CHATGPT, ApiKey("sk-test-FAKE-1111"))
        keyStore.set(Provider.DEEPSEEK, ApiKey("sk-test-FAKE-2222"))
    }

    @After
    fun stop() {
        for (server in listOf(claudeServer, chatGptServer, deepSeekServer)) server.shutdown()
    }

    @Test
    fun claudeReturns500AndChatGptAnswers() = runBlocking {
        // The SDK retries a 500 once, so Claude is asked twice.
        repeat(2) { claudeServer.enqueue(json(500, CLAUDE_ERROR).setHeader("retry-after-ms", "10")) }
        chatGptServer.enqueue(json(200, CHATGPT_ANSWER))

        val result = router.send(listOf(ChatMessage(ChatMessage.Role.USER, "Plan my week")))

        assertEquals(
            RouteResult.Answered(
                text = "Hello there.",
                provider = Provider.CHATGPT,
                model = "gpt-6.2-sol",
                attempts = listOf(
                    Attempt(Provider.CLAUDE, Outcome.SERVER, "Claude had a server problem (HTTP 500)"),
                ),
            ),
            result,
        )

        assertEquals(2, claudeServer.requestCount)
        assertEquals(1, chatGptServer.requestCount)
        assertEquals(0, deepSeekServer.requestCount)

        val claudeRequest = claudeServer.takeRequest()
        assertEquals("/v1/messages", claudeRequest.path)
        assertEquals("Bearer sk-test-FAKE-0000", claudeRequest.getHeader("Authorization"))
        val chatGptRequest = chatGptServer.takeRequest()
        assertEquals("/v1/responses", chatGptRequest.path)
        assertEquals("Bearer sk-test-FAKE-1111", chatGptRequest.getHeader("Authorization"))

        // 12 input tokens at 2.00 and 5 output tokens at 10.00 USD per million: 24 + 50 micro-dollars.
        assertEquals(74L, spend.spentToday(Provider.CHATGPT))
        assertEquals(0L, spend.spentToday(Provider.CLAUDE))
        assertEquals(0L, spend.spentToday(Provider.DEEPSEEK))
    }

    private fun rootOf(server: MockWebServer): String = server.url("/").toString().removeSuffix("/")

    private fun json(code: Int, body: String): MockResponse =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    private companion object {
        const val CLAUDE_ERROR =
            """{"type": "error", "error": {"type": "api_error", "message": "Internal server error"}}"""

        val CHATGPT_ANSWER = """
            {
              "id": "resp_0a1b2c3d",
              "object": "response",
              "created_at": 1797000000,
              "status": "completed",
              "error": null,
              "incomplete_details": null,
              "instructions": "You are Geeg, a concise personal assistant.",
              "max_output_tokens": 4096,
              "model": "gpt-6.2-sol",
              "output": [
                {
                  "type": "message",
                  "id": "msg_0a1b",
                  "status": "completed",
                  "role": "assistant",
                  "content": [{"type": "output_text", "text": "Hello there.", "annotations": []}]
                }
              ],
              "parallel_tool_calls": true,
              "store": false,
              "temperature": 1.0,
              "tool_choice": "auto",
              "tools": [],
              "top_p": 1.0,
              "metadata": {},
              "usage": {
                "input_tokens": 12,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens": 5,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 17
              }
            }
        """.trimIndent()
    }
}
