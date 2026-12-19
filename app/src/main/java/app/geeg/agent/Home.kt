package app.geeg.agent

import java.net.InetAddress
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.longOrNull
import okhttp3.Dns
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/**
 * A model service on cfg's own laptop, reached at home only: over the USB cable or the home Wi-Fi.
 * Today that is one thing, the service that asks Claude Code signed in with his Claude plan
 * (laptop/geegee/claude_plan.py). [send] finds a route that answers, makes sure it is his laptop,
 * and signs what it sends; [path] is what follows "/v1". Code 0: the laptop was not there.
 */
fun interface HomeHttp {
    suspend fun send(key: String, path: String, body: String?): HttpReply
}

/**
 * The link to a home service as it is saved: "<token>@<address>:<port>", more addresses after a
 * comma. The token is made on the laptop, handed over once by the link script, and never sent.
 */
data class HomeLink(val token: String, val addresses: List<String>) {

    /** The cable first (the laptop keeps the port open with adb reverse), then the home network. */
    val routes: List<String> get() = (listOf("127.0.0.1:" + addresses.first().substringAfterLast(':')) + addresses).distinct()

    /** The link as it is saved. */
    val key: String get() = token + "@" + addresses.joinToString(",")

    /**
     * The same link with the laptop where it says it is today (the router may give it another address);
     * null when [now] is nothing new or nothing usable.
     */
    fun movedTo(now: List<String>): HomeLink? {
        val clean = now.map { it.trim() }.filter { ADDRESS.matches(it) }.distinct()
        return if (clean.isEmpty() || clean == addresses) null else copy(addresses = clean)
    }

    override fun toString() = "HomeLink(token=•••, $addresses)"

    companion object {
        private val ADDRESS = Regex("""^[A-Za-z0-9.-]{1,60}:\d{2,5}$""")

        fun parse(key: String): HomeLink? {
            val token = key.substringBeforeLast('@', "").trim()
            val addresses = key.substringAfterLast('@', "").split(',').map { it.trim() }.filter { it.isNotEmpty() }
            if (token.length < MIN_TOKEN || addresses.isEmpty() || addresses.any { !ADDRESS.matches(it) }) return null
            return HomeLink(token, addresses)
        }

        /** The laptop's addresses of a saved link, for its page; never the token. */
        fun where(key: String?): List<String> = key?.let(::parse)?.addresses.orEmpty()

        private const val MIN_TOKEN = 32
    }
}

/**
 * What both sides sign, the same as in claude_plan.py. The token never travels: the laptop proves
 * it holds it ([hello]) before any question is sent, each request carries a time, a nonce and an
 * HMAC over method, path and body ([request]), and each answer is signed the same way ([reply]).
 */
object HomeSign {
    fun sha(bytes: ByteArray): String = hex(MessageDigest.getInstance("SHA-256").digest(bytes))

    fun mac(token: String, text: String): String {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(token.toByteArray(Charsets.UTF_8), "HmacSHA256"))
        return hex(mac.doFinal(text.toByteArray(Charsets.UTF_8)))
    }

    fun hello(token: String, nonce: String, at: Long): String = mac(token, "hello\n$nonce\n$at")

    fun request(token: String, method: String, path: String, at: String, nonce: String, body: ByteArray): String =
        mac(token, "$method\n$path\n$at\n$nonce\n${sha(body)}")

    fun reply(token: String, nonce: String, status: Int, body: ByteArray): String = mac(token, "reply\n$nonce\n$status\n${sha(body)}")

    /** Compared in the same time whatever differs, so a wrong guess learns nothing from how long it took. */
    fun same(a: String, b: String): Boolean = MessageDigest.isEqual(a.toByteArray(Charsets.UTF_8), b.toByteArray(Charsets.UTF_8))

    fun nonce(random: SecureRandom = SecureRandom()): String =
        Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(18).also(random::nextBytes))

    private fun hex(bytes: ByteArray) = bytes.joinToString("") { "%02x".format(it) }
}

/**
 * Reaches a home service with OkHttp. Plain HTTP, which the app allows only to this phone itself
 * (the cable) and to the one name the laptop is asked for under ([HOME_HOST], network_security_config).
 * A route is used only after the laptop there has proved it holds the token; an answer whose
 * signature is wrong is not believed.
 */
class OkHomeHttp(
    private val now: () -> Long = System::currentTimeMillis,
    /** How long a laptop that proved itself is taken at its word before it is asked again. */
    private val trustMs: Long = 60_000,
) : HomeHttp {

    /** The quick look for the laptop: away from home nothing answers, and that has to be known fast. */
    private val quick = OkHttpClient.Builder()
        // It answers where it is asked or not at all: nothing is followed to another address.
        .followRedirects(false)
        .connectTimeout(1_500, TimeUnit.MILLISECONDS)
        .readTimeout(3, TimeUnit.SECONDS)
        .callTimeout(4, TimeUnit.SECONDS)
        .build()

    /** The question itself: Claude may think for minutes before its first word. */
    private val patient = quick.newBuilder()
        .connectTimeout(3, TimeUnit.SECONDS)
        .readTimeout(240, TimeUnit.SECONDS)
        .callTimeout(300, TimeUnit.SECONDS)
        .build()

    /** route -> (the laptop's clock minus this phone's, in seconds; when that was proved). */
    private val proved = ConcurrentHashMap<String, Pair<Long, Long>>()

    @Volatile private var lastGood: String? = null

    /** Clients that ask for the laptop under its one name, one per address it may be at. */
    private val named = ConcurrentHashMap<String, OkHttpClient>()

    private fun cable(route: String) = route.startsWith("127.")

    /**
     * Over the cable the address is this phone's own. Over Wi-Fi the laptop is asked for under one fixed
     * name whatever address the router gave it: the app allows plain HTTP to that name only, and this
     * client alone decides which address the name stands for (the one in the link).
     */
    private fun url(route: String, rest: String) = if (cable(route)) "http://$route$rest" else "http://$HOME_HOST:${route.substringAfterLast(':')}$rest"

    private fun client(base: OkHttpClient, route: String): OkHttpClient = if (cable(route)) base else named.getOrPut((if (base === quick) "q " else "p ") + route) {
        val host = route.substringBeforeLast(':')
        base.newBuilder().dns(object : Dns { override fun lookup(hostname: String): List<InetAddress> = InetAddress.getAllByName(host).toList() }).build()
    }

    /** The route the last answer came over ("127.0.0.1:8780" is the cable), for the page. */
    fun lastRoute(): String? = lastGood

    override suspend fun send(key: String, path: String, body: String?): HttpReply = withContext(Dispatchers.IO) {
        // A link that cannot be read is like a key that is refused.
        val link = HomeLink.parse(key) ?: return@withContext HttpReply(401, "")
        val routes = link.routes.sortedByDescending { it == lastGood }
        var refused: HttpReply? = null
        for (route in routes) {
            val reply = ask(route, link.token, path, body) ?: continue
            if (reply.code == 401) { refused = reply; continue }
            lastGood = route
            return@withContext reply
        }
        refused ?: HttpReply(0, "")
    }

    /** One route: null when the laptop is not there or what answered is not his laptop. */
    private fun ask(route: String, token: String, path: String, body: String?): HttpReply? {
        var offset = proved[route]?.takeIf { now() - it.second < trustMs }?.first
        if (offset == null) {
            offset = hello(route, token) ?: return null
            proved[route] = offset to now()
        }
        val first = signed(route, token, offset, path, body) ?: return null
        if (first.code != 401) return first
        // Refused: the proof may be stale (the laptop's clock moved). Once more from the start.
        proved.remove(route)
        val again = hello(route, token) ?: return null
        proved[route] = again to now()
        return signed(route, token, again, path, body)
    }

    /** The laptop's clock minus this phone's when what answers holds the token; null otherwise. */
    private fun hello(route: String, token: String): Long? = runCatching {
        val nonce = HomeSign.nonce()
        client(quick, route).newCall(Request.Builder().url(url(route, "/v1/hello?n=$nonce")).get().build()).execute().use { r ->
            if (r.code != 200) return@use null
            val json = Json.parseToJsonElement(r.body?.string().orEmpty()) as? JsonObject ?: return@use null
            val at = (json["time"] as? JsonPrimitive)?.longOrNull ?: return@use null
            val proof = (json["proof"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return@use null
            if (HomeSign.same(proof, HomeSign.hello(token, nonce, at))) at - now() / 1000 else null
        }
    }.getOrNull()

    private fun signed(route: String, token: String, offset: Long, path: String, body: String?): HttpReply? = runCatching {
        val bytes = body?.toByteArray(Charsets.UTF_8) ?: ByteArray(0)
        val method = if (body == null) "GET" else "POST"
        val at = (now() / 1000 + offset).toString()
        val nonce = HomeSign.nonce()
        val request = Request.Builder().url(url(route, "/v1$path"))
            .apply { if (body == null) get() else post(bytes.toRequestBody(JSON)) }
            .header("X-Geegee-Time", at)
            .header("X-Geegee-Nonce", nonce)
            .header("X-Geegee-Sign", HomeSign.request(token, method, "/v1$path", at, nonce, bytes))
            .build()
        client(patient, route).newCall(request).execute().use { r ->
            val answer = r.body?.bytes() ?: ByteArray(0)
            val sign = r.header("X-Geegee-Sign")
            when {
                sign != null && HomeSign.same(sign, HomeSign.reply(token, nonce, r.code, answer)) ->
                    HttpReply(r.code, String(answer, Charsets.UTF_8), r.header("Retry-After")?.trim()?.toLongOrNull())
                // Its refusal of a signature is not signed: it does not know this phone's token (any more).
                r.code == 401 -> HttpReply(401, "")
                else -> null
            }
        }
    }.getOrNull()

    companion object {
        /** The one name the laptop is asked for under on the home network. It is in no name service: the link says where it is. */
        const val HOME_HOST = "geegee-laptop.local"
        private val JSON = "application/json; charset=utf-8".toMediaType()
    }
}
