package app.geeg.providers

import app.geeg.keys.ApiKey
import app.geeg.providers.ProviderResult.Failure
import app.geeg.providers.ProviderResult.Success
import java.io.ByteArrayOutputStream
import java.io.PrintStream
import java.time.Duration
import java.util.concurrent.TimeUnit
import java.util.logging.Handler
import java.util.logging.Level
import java.util.logging.LogRecord
import java.util.logging.Logger
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * What every provider client must do, checked against a local MockWebServer. Each provider's test
 * class supplies its own client, paths and response bodies.
 */
abstract class ChatClientContractTest {

    protected val server = MockWebServer()
    protected val key = ApiKey("sk-test-FAKE-0000")
    protected val conversation = listOf(
        ChatMessage(ChatMessage.Role.USER, "Hi"),
        ChatMessage(ChatMessage.Role.ASSISTANT, "Hello."),
        ChatMessage(ChatMessage.Role.USER, "Say hello again"),
    )

    protected abstract val providerName: String
    protected abstract val model: String
    protected abstract val expectedPath: String
    protected abstract val authHeaderName: String
    protected abstract val authHeaderValue: String

    /** [serverUrl] has no trailing slash. */
    protected abstract fun newClient(serverUrl: String, readTimeout: Duration): ChatClient

    /** A normal answer "Hello there." that used 12 input and 5 output tokens. */
    protected abstract val successBody: String
    protected abstract val refusalBody: String
    protected abstract val emptyAnswerBody: String

    /** An error body in the provider's own format. It repeats the key, as a careless server might. */
    protected abstract fun errorBody(message: String): String

    private val client by lazy { newClient(serverUrl(), Duration.ofSeconds(10)) }

    @Before
    fun startServer() = server.start()

    @After
    fun stopServer() = server.shutdown()

    @Test
    fun parsesTheAnswerAndTheTokenUsage() {
        server.enqueue(json(200, successBody))

        val result = complete()

        assertEquals(Success("Hello there.", inputTokens = 12, outputTokens = 5, model = model), result)
    }

    @Test
    fun postsToTheOfficialPathWithTheKeyInTheAuthHeader() {
        server.enqueue(json(200, successBody))

        complete()

        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals(expectedPath, request.path)
        assertEquals(authHeaderValue, request.getHeader(authHeaderName))
    }

    @Test
    fun sendsTheKeyOnlyInTheAuthHeader() {
        server.enqueue(json(200, successBody))

        complete()

        val request = server.takeRequest()
        val carriers = request.headers.names().filter { key.value in request.headers.values(it).joinToString() }
        assertEquals(listOf(authHeaderName.lowercase()), carriers.map { it.lowercase() })
        assertFalse(key.value in request.path.orEmpty())
        assertFalse(key.value in request.body.readUtf8())
    }

    @Test
    fun sendsTheModelAndTheOutputLimit() {
        server.enqueue(json(200, successBody))

        complete()

        val body = server.takeRequest().bodyJson()
        assertEquals("\"$model\"", body.getValue("model").toString())
        assertEquals("4096", body.getValue(maxTokensField).toString())
        assertFalse(body.toString(), "\"stream\":true" in body.toString())
    }

    protected abstract val maxTokensField: String

    @Test
    fun http401IsAnAuthFailure() {
        server.enqueue(json(401, errorBody("Incorrect API key provided: ${key.value}")))

        assertFailure(Failure.Kind.AUTH, complete())
        assertEquals(1, server.requestCount)
    }

    @Test
    fun http429IsARateLimitFailureAfterOneRetry() {
        repeat(2) { server.enqueue(json(429, errorBody("Slow down")).setHeader("retry-after-ms", "10")) }

        assertFailure(Failure.Kind.RATE_LIMIT, complete())
        assertEquals(2, server.requestCount)
    }

    @Test
    fun http500IsAServerFailureAfterOneRetry() {
        repeat(2) { server.enqueue(json(500, errorBody("Boom")).setHeader("retry-after-ms", "10")) }

        assertFailure(Failure.Kind.SERVER, complete())
        assertEquals(2, server.requestCount)
    }

    @Test
    fun http400IsABadRequestFailure() {
        server.enqueue(json(400, errorBody("Unknown model")))

        assertFailure(Failure.Kind.BAD_REQUEST, complete())
        assertEquals(1, server.requestCount)
    }

    @Test
    fun aBodyThatIsNotJsonIsAServerFailure() {
        server.enqueue(MockResponse().setResponseCode(200).setBody("<html>not json ${key.value}"))

        assertFailure(Failure.Kind.SERVER, complete())
    }

    @Test
    fun jsonWithoutTheExpectedFieldsIsAServerFailure() {
        server.enqueue(json(200, """{"unexpected":"${key.value}"}"""))

        assertFailure(Failure.Kind.SERVER, complete())
    }

    @Test
    fun aDroppedConnectionIsANetworkFailure() {
        repeat(2) { server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START)) }

        assertFailure(Failure.Kind.NETWORK, complete())
    }

    @Test
    fun aServerThatNeverAnswersIsANetworkFailure() {
        repeat(2) { server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE)) }
        val impatient = newClient(serverUrl(), Duration.ofMillis(300))

        val result = runBlocking { impatient.complete(model, conversation, key) }

        assertFailure(Failure.Kind.NETWORK, result)
    }

    @Test
    fun aRefusalIsARefusalFailure() {
        server.enqueue(json(200, refusalBody))

        assertFailure(Failure.Kind.REFUSAL, complete())
    }

    @Test
    fun anAnswerWithoutTextIsAnEmptyFailure() {
        server.enqueue(json(200, emptyAnswerBody))

        assertFailure(Failure.Kind.EMPTY, complete())
    }

    @Test
    fun cancellingStopsTheWaitAndReturnsNoResult() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))
        val call = async(Dispatchers.Default) { client.complete(model, conversation, key) }
        server.takeRequest(5, TimeUnit.SECONDS)

        withTimeout(2_000) { call.cancelAndJoin() }

        assertTrue(call.isCancelled)
        assertTrue(call.getCompletionExceptionOrNull() is CancellationException)
    }

    @Test
    fun nothingPrintedOrLoggedDuringCallsContainsTheKey() {
        val printed = ByteArrayOutputStream()
        val logged = StringBuilder()
        // MockWebServer logs from its own threads while the test thread logs too; a bare
        // StringBuilder corrupts under that and made this test fail now and then.
        val handler = object : Handler() {
            override fun publish(record: LogRecord) {
                val text = record.message + "\n" + record.thrown?.stackTraceToString().orEmpty() + "\n"
                synchronized(logged) { logged.append(text) }
            }

            override fun flush() = Unit

            override fun close() = Unit
        }
        val rootLogger = Logger.getLogger("")
        val oldOut = System.out
        val oldErr = System.err
        val oldLevel = rootLogger.level
        val capture = PrintStream(printed, true)
        System.setOut(capture)
        System.setErr(capture)
        rootLogger.level = Level.ALL
        rootLogger.addHandler(handler)
        try {
            server.enqueue(json(200, successBody))
            server.enqueue(json(401, errorBody("Incorrect API key provided: ${key.value}")))
            server.enqueue(MockResponse().setResponseCode(200).setBody("not json ${key.value}"))
            repeat(2) { server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START)) }
            val results = List(4) { complete() }
            capture.println(results)
        } finally {
            rootLogger.removeHandler(handler)
            rootLogger.level = oldLevel
            System.setOut(oldOut)
            System.setErr(oldErr)
        }

        val output = printed.toString(Charsets.UTF_8) + synchronized(logged) { logged.toString() }
        assertTrue("the results were captured, got: $output", "Hello there." in output)
        assertFalse("the key was printed or logged", key.value in output)
    }

    protected fun complete(): ProviderResult = runBlocking { client.complete(model, conversation, key) }

    protected fun json(code: Int, body: String): MockResponse =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    protected fun RecordedRequest.bodyJson(): JsonObject = Json.parseToJsonElement(body.readUtf8()).jsonObject

    private fun serverUrl(): String = server.url("/").toString().removeSuffix("/")

    private fun assertFailure(kind: Failure.Kind, result: ProviderResult) {
        assertTrue("expected a failure but got $result", result is Failure)
        result as Failure
        assertEquals(kind, result.kind)
        assertTrue(result.safeMessage, providerName in result.safeMessage)
        assertFalse("the key is in the failure", key.value in result.toString())
    }
}
