package app.geeg.agent

import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The one web client every model service is asked through: what it sends, and what it makes of the answer. */
class OkBrainHttpTest {

    private val service = MockWebServer().apply { start() }
    private val http = OkBrainHttp()

    private fun url(path: String) = service.url(path).toString()

    @After
    fun stop() = service.shutdown()

    @Test
    fun aRequestIsPostedAsJsonWithTheServicesOwnHeaders() = runTest {
        service.enqueue(MockResponse().setBody("""{"ok":true}"""))
        val reply = http.send(url("/v1/messages"), mapOf("x-api-key" to "sk-test", "anthropic-version" to "2026-10-21"), """{"model":"m"}""")
        assertEquals(HttpReply(200, """{"ok":true}"""), reply)
        val got = service.takeRequest()
        assertEquals("POST", got.method)
        assertEquals("/v1/messages", got.path)
        assertEquals("sk-test", got.getHeader("x-api-key"))
        assertEquals("2026-10-21", got.getHeader("anthropic-version"))
        assertTrue(got.getHeader("Content-Type").orEmpty().startsWith("application/json"))
        assertNull(got.getHeader("Authorization"))
        assertEquals("""{"model":"m"}""", got.body.readUtf8())
    }

    @Test
    fun withoutABodyItOnlyAsks() = runTest {
        service.enqueue(MockResponse().setBody("""{"data":[]}"""))
        val reply = http.send(url("/v1/models"), mapOf("Authorization" to "Bearer k"), null)
        assertEquals(200, reply.code)
        val got = service.takeRequest()
        assertEquals("GET", got.method)
        assertEquals("Bearer k", got.getHeader("Authorization"))
        assertEquals(0L, got.bodySize)
    }

    @Test
    fun aRefusalComesBackWithItsStatusAndHowLongToWait() = runTest {
        service.enqueue(MockResponse().setResponseCode(429).setHeader("Retry-After", "30").setBody("""{"error":"slow down"}"""))
        assertEquals(HttpReply(429, """{"error":"slow down"}""", retryAfterSeconds = 30), http.send(url("/chat/completions"), emptyMap(), "{}"))
        // A date instead of a number of seconds is not guessed at.
        service.enqueue(MockResponse().setResponseCode(429).setHeader("Retry-After", "Fri, 18 Dec 2026 23:00:00 GMT"))
        assertNull(http.send(url("/chat/completions"), emptyMap(), "{}").retryAfterSeconds)
    }

    @Test
    fun aServiceThatCannotBeReachedIsStatusNought() = runTest {
        val other = MockWebServer().apply { start() }
        val gone = other.url("/chat/completions").toString()
        other.shutdown()
        assertEquals(HttpReply(0, ""), http.send(gone, emptyMap(), "{}"))
    }
}
