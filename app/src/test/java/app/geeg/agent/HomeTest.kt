package app.geeg.agent

import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The link to cfg's laptop (his Claude plan, laptop/geegee/claude_plan.py): what is saved, what is
 * signed, and that a question only ever goes to a laptop that proved it holds the token.
 */
class HomeTest {

    private val token = "t".repeat(43)
    private val laptop = MockWebServer()
    private val seen = mutableListOf<RecordedRequest>()
    private val bodies = mutableListOf<String>()

    /** What the laptop answers a rightly signed request with: status, body, Retry-After. */
    private var reply: (path: String, body: String) -> Triple<Int, String, String?> = { _, _ -> Triple(200, """{"ok":true}""", null) }

    /** A stand-in for the laptop's service. [holds]: the token it proves; [checks]: the token it checks requests with. */
    private fun serve(holds: String = token, checks: String = holds, signs: Boolean = true, skewSeconds: Long = 0) {
        laptop.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                synchronized(seen) { seen += request }
                val url = request.requestUrl!!
                if (url.encodedPath == "/v1/hello") {
                    val nonce = url.queryParameter("n").orEmpty()
                    val at = System.currentTimeMillis() / 1000 + skewSeconds
                    return MockResponse().setBody("""{"service":"geegee-claude","time":$at,"proof":"${HomeSign.hello(holds, nonce, at)}"}""")
                }
                val body = request.body.readByteArray()
                synchronized(bodies) { bodies += String(body) }
                val nonce = request.getHeader("X-Geegee-Nonce").orEmpty()
                val at = request.getHeader("X-Geegee-Time").orEmpty()
                val signed = HomeSign.same(request.getHeader("X-Geegee-Sign").orEmpty(), HomeSign.request(checks, request.method!!, url.encodedPath, at, nonce, body))
                if (!signed) return MockResponse().setResponseCode(401).setBody("""{"error":{"message":"not signed with this laptop's token"}}""")
                val (code, text, retry) = reply(url.encodedPath, String(body))
                return MockResponse().setResponseCode(code).setBody(text).apply {
                    if (signs) setHeader("X-Geegee-Sign", HomeSign.reply(holds, nonce, code, text.toByteArray()))
                    if (retry != null) setHeader("Retry-After", retry)
                }
            }
        }
        laptop.start()
    }

    private fun key() = "$token@127.0.0.1:${laptop.port}"
    private fun paths() = synchronized(seen) { seen.map { it.requestUrl!!.encodedPath } }

    @After
    fun stop() = runCatching { laptop.shutdown() }.let { }

    @Test
    fun aSavedLinkIsATokenAndTheLaptopsAddresses() {
        val link = HomeLink.parse("$token@192.168.1.30:8780")!!
        assertEquals(token, link.token)
        assertEquals(listOf("192.168.1.30:8780"), link.addresses)
        // The cable first, then the home network.
        assertEquals(listOf("127.0.0.1:8780", "192.168.1.30:8780"), link.routes)
        assertEquals(listOf("127.0.0.1:8780"), HomeLink.parse("$token@127.0.0.1:8780")!!.routes)
        assertEquals(listOf("192.168.1.30:8780", "192.168.1.7:8780"), HomeLink.parse(" $token@192.168.1.30:8780, 192.168.1.7:8780 ")!!.addresses)
        // Not a link: too short a token, no address, a web address, no port.
        listOf("", "short@192.168.1.30:8780", token, "$token@", "$token@http://example.com/x", "$token@192.168.1.30", "$token@a b:80")
            .forEach { assertNull(it, HomeLink.parse(it)) }
        // The token is never in what is printed, and the page gets the addresses only.
        assertFalse(token in link.toString())
        assertEquals(listOf("192.168.1.30:8780"), HomeLink.where("$token@192.168.1.30:8780"))
        assertEquals(emptyList<String>(), HomeLink.where(null))
        assertEquals(emptyList<String>(), HomeLink.where("not a link"))
    }

    @Test
    fun theLinkFollowsTheLaptopWhenTheRouterMovesIt() {
        val link = HomeLink.parse("$token@192.168.1.30:8780")!!
        // Nothing new, nothing at all, nothing usable: the link stays.
        assertNull(link.movedTo(listOf("192.168.1.30:8780")))
        assertNull(link.movedTo(emptyList()))
        assertNull(link.movedTo(listOf("not an address", "http://example.com/x")))
        val moved = link.movedTo(listOf(" 192.168.1.44:8780 ", "junk"))!!
        assertEquals("$token@192.168.1.44:8780", moved.key)
        assertEquals(listOf("127.0.0.1:8780", "192.168.1.44:8780"), moved.routes)
        assertEquals(link, HomeLink.parse(link.key))
    }

    @Test
    fun overWiFiTheLaptopIsAskedForUnderItsOneNameWhateverItsAddress() = runTest {
        serve()
        val dead = MockWebServer().apply { start() }.let { server -> server.port.also { server.shutdown() } }
        val http = OkHomeHttp()
        // The cable's port and the first address are dead; the second address is where the laptop is.
        assertEquals(200, http.send("$token@localhost:$dead,localhost:${laptop.port}", "/status", null).code)
        assertEquals("localhost:${laptop.port}", http.lastRoute())
        // What goes out names the laptop by its one name, never by the address: that name is all the app may reach in plain HTTP.
        assertEquals("${OkHomeHttp.HOME_HOST}:${laptop.port}", seen.last().getHeader("Host"))
    }

    @Test
    fun thePhoneSignsExactlyAsTheLaptopDoes() {
        // The same inputs through claude_plan.py's hello_proof, request_sign, reply_sign and sha.
        assertEquals("a2069d1733298112a64d4a49da7678544bf34c91b5772ed8e827a10bceacce34", HomeSign.hello(token, "nonce-nonce-nonce-1", 1797650000))
        assertEquals(
            "d88428ca096c24c3143a91dcbd22c4d84cb3ba94bda72d3737d48f6f43d3a62c",
            HomeSign.request(token, "POST", "/v1/chat/completions", "1797650000", "nonce-nonce-nonce-2", """{"model":"claude-sonnet-5-5"}""".toByteArray()),
        )
        assertEquals("2c8f9339809bc26138a681b1cff175052695eeee17d0321e4fdabb2ccde23555", HomeSign.request(token, "GET", "/v1/status", "1797650000", "nonce-nonce-nonce-3", ByteArray(0)))
        assertEquals("dc12eddcfdd2a6085ea3cbe0c71ce6379677b692062ba66372c77668f5472f51", HomeSign.reply(token, "nonce-nonce-nonce-2", 200, """{"ok":true,"text":"café"}""".toByteArray()))
        assertEquals("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", HomeSign.sha(ByteArray(0)))
        assertTrue(HomeSign.same("abc", "abc"))
        assertFalse(HomeSign.same("abc", "abd"))
        // A nonce is fresh each time and fits what the laptop takes (16 to 64 letters, digits, - and _).
        val nonces = List(20) { HomeSign.nonce() }
        assertEquals(20, nonces.toSet().size)
        assertTrue(nonces.all { Regex("^[A-Za-z0-9_-]{16,64}$").matches(it) })
    }

    @Test
    fun aQuestionGoesOutSignedOnlyAfterTheLaptopProvedItselfAndTheTokenNeverTravels() = runTest {
        serve()
        reply = { _, _ -> Triple(200, """{"choices":[{"message":{"content":"Four."}}]}""", null) }
        val http = OkHomeHttp()
        val got = http.send(key(), "/chat/completions", """{"model":"claude-sonnet-5-5","messages":[]}""")
        assertEquals(HttpReply(200, """{"choices":[{"message":{"content":"Four."}}]}"""), got)
        assertEquals(listOf("/v1/hello", "/v1/chat/completions"), paths())
        assertEquals(listOf("""{"model":"claude-sonnet-5-5","messages":[]}"""), bodies)
        val asked = seen.last()
        assertEquals("POST", asked.method)
        assertNull(asked.getHeader("Authorization"))
        assertTrue(asked.getHeader("Content-Type").orEmpty().startsWith("application/json"))
        // Nowhere in what was sent: not in an address, not in a header.
        seen.forEach { r ->
            assertFalse(token in r.requestUrl.toString())
            r.headers.forEach { (_, value) -> assertFalse(token in value) }
        }
        assertEquals("127.0.0.1:${laptop.port}", http.lastRoute())
    }

    @Test
    fun whatAnswersWithoutTheTokenGetsNoQuestion() = runTest {
        // A stranger's device at the laptop's address on some other network.
        serve(holds = "x".repeat(43))
        val got = OkHomeHttp().send(key(), "/chat/completions", """{"model":"m","messages":[{"role":"user","content":"which phone"}]}""")
        assertEquals(HttpReply(0, ""), got)
        assertTrue(paths().all { it == "/v1/hello" })
        assertTrue(bodies.isEmpty())
    }

    @Test
    fun anAnswerThatIsNotSignedIsNotBelieved() = runTest {
        serve(signs = false)
        assertEquals(HttpReply(0, ""), OkHomeHttp().send(key(), "/models", null))
    }

    @Test
    fun aLaptopThatProvedItselfIsNotAskedToAgainForAWhile() = runTest {
        serve()
        var clock = 1_000_000_000_000L
        val http = OkHomeHttp(now = { clock }, trustMs = 60_000)
        // The stand-in checks no clock, so a made-up one is fine here.
        assertEquals(200, http.send(key(), "/status", null).code)
        assertEquals(200, http.send(key(), "/status", null).code)
        assertEquals(listOf("/v1/hello", "/v1/status", "/v1/status"), paths())
        assertEquals("GET", seen.last().method)
        clock += 61_000
        assertEquals(200, http.send(key(), "/status", null).code)
        assertEquals(listOf("/v1/hello", "/v1/status", "/v1/status", "/v1/hello", "/v1/status"), paths())
    }

    @Test
    fun theRequestCarriesTheLaptopsTimeNotThePhones() = runTest {
        serve(skewSeconds = 5_000)
        assertEquals(200, OkHomeHttp().send(key(), "/status", null).code)
        val at = seen.last().getHeader("X-Geegee-Time")!!.toLong()
        val ahead = at - System.currentTimeMillis() / 1000
        assertTrue("ahead by $ahead", ahead in 4_990..5_010)
    }

    @Test
    fun aLaptopThatNoLongerKnowsThisPhoneRefusesAndThatIsPassedOn() = runTest {
        // It still proves the token (an old link) but checks requests against a new one.
        serve(checks = "n".repeat(43))
        assertEquals(401, OkHomeHttp().send(key(), "/status", null).code)
    }

    @Test
    fun aLinkThatCannotBeReadIsARefusalAndNothingGoesOut() = runTest {
        serve()
        assertEquals(401, OkHomeHttp().send("not a link", "/status", null).code)
        assertTrue(seen.isEmpty())
    }

    @Test
    fun whenItStepsBackItSaysForHowLong() = runTest {
        serve()
        reply = { _, _ -> Triple(429, """{"error":{"message":"Your Claude plan's usage is at 86% this week."}}""", "1800") }
        val got = OkHomeHttp().send(key(), "/chat/completions", "{}")
        assertEquals(429, got.code)
        assertEquals(1800L, got.retryAfterSeconds)
        assertTrue("86%" in got.body)
    }

    @Test
    fun withNoLaptopThereItSaysSoAndTheNextAddressIsTried() = runTest {
        // Nothing listens on the first address (nor on the cable's port, which is the same number); the second is the laptop.
        val dead = MockWebServer().apply { start() }.let { server -> server.port.also { server.shutdown() } }
        assertEquals(HttpReply(0, ""), OkHomeHttp().send("$token@127.0.0.1:$dead", "/status", null))
        serve()
        val http = OkHomeHttp()
        assertEquals(200, http.send("$token@127.0.0.1:$dead,127.0.0.1:${laptop.port}", "/status", null).code)
        assertEquals("127.0.0.1:${laptop.port}", http.lastRoute())
    }
}
