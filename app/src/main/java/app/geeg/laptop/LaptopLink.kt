package app.geeg.laptop

import android.content.SharedPreferences
import app.geeg.keys.ApiKey
import app.geeg.keys.SecretCipher
import app.geeg.providers.ChatClient
import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import app.geeg.providers.ProviderResult
import app.geeg.router.KeySource
import app.geeg.router.ModelSource
import java.io.File
import java.security.GeneralSecurityException
import java.util.Base64
import org.json.JSONObject

/** Where the Geeg Laptop app is and the phone token it gave the N30 (docs/LAPTOP_APP.md "N30 hand-off"). */
data class LaptopLink(val url: String, val token: ApiKey) {
    override fun toString() = "LaptopLink($url, token=•••)"

    companion object {
        /** Port 8770 in the live app; the farm build (app.geeg.test) uses the laptop sandbox port. */
        const val DEFAULT_URL = "http://192.168.1.7:" + app.geeg.BuildConfig.LAPTOP_PORT

        /** Model name the laptop app reads as "pick the machine and model yourself". */
        const val AUTO_MODEL = "geeg-auto"
    }
}

/**
 * Keeps the laptop link. The token is stored only as the cipher's output; the URL in plain text.
 * [importFrom] reads a one-time link file (written with root into the app's own files folder, so
 * no other app can plant one), saves it and deletes the file, so the token never stays in plain text.
 */
class LaptopLinkStore(private val prefs: SharedPreferences, private val cipher: SecretCipher) {

    @Volatile private var cached: LaptopLink? = null
    @Volatile private var loaded = false

    fun get(): LaptopLink? {
        if (loaded) return cached
        val url = prefs.getString(URL, null)
        val blob = prefs.getString(TOKEN, null)
        cached = if (url == null || blob == null) null else try {
            LaptopLink(url, ApiKey(String(cipher.decrypt(Base64.getDecoder().decode(blob)), Charsets.UTF_8)))
        } catch (e: GeneralSecurityException) {
            null
        } catch (e: IllegalArgumentException) {
            null
        }
        loaded = true
        return cached
    }

    /** Saves a link; a blank token or a URL that is not http(s) is refused (returns false). */
    fun set(url: String, token: String): Boolean {
        val cleanUrl = url.trim().trimEnd('/')
        val cleanToken = token.trim()
        if (cleanToken.isEmpty() || !(cleanUrl.startsWith("http://") || cleanUrl.startsWith("https://"))) return false
        val blob = try {
            cipher.encrypt(cleanToken.toByteArray(Charsets.UTF_8))
        } catch (e: GeneralSecurityException) {
            return false
        }
        prefs.edit().putString(URL, cleanUrl).putString(TOKEN, Base64.getEncoder().encodeToString(blob)).commit()
        cached = LaptopLink(cleanUrl, ApiKey(cleanToken))
        loaded = true
        return true
    }

    fun clear() {
        prefs.edit().remove(URL).remove(TOKEN).commit()
        cached = null
        loaded = true
    }

    /** {"url": "...", "token": "..."} → saved, then the file is deleted. True when a link was saved. */
    fun importFrom(file: File): Boolean {
        if (!file.isFile) return false
        val saved = try {
            val json = JSONObject(file.readText())
            set(json.optString("url", LaptopLink.DEFAULT_URL).ifBlank { LaptopLink.DEFAULT_URL }, json.optString("token"))
        } catch (e: Exception) {
            false
        }
        file.delete()
        return saved
    }

    private companion object {
        const val URL = "laptop_url"
        const val TOKEN = "laptop_token"
    }
}

/** How the phone reaches the laptop app right now, shown on the link card. */
enum class LinkState { OFF, WIFI, USB, RECONNECTING }

/**
 * While hand-off is on and a link is saved, the router's Laptop provider means the Geeg Laptop app:
 * its URL, its phone token and the [LaptopLink.AUTO_MODEL] model. Otherwise everything is as before
 * (the old hub URL, the Laptop key and model from Settings).
 *
 * Staying connected (cfg, Dec 16: "auto reconnect whenever it disconnects"): each request tries the
 * route that last worked first, then the other one (the saved Wi-Fi address and [USB_URL], which
 * the laptop keeps open with adb reverse), and retries a few times with short waits before the
 * phone answers instead. [watch] probes both routes in the background so the next request starts
 * on a working one.
 */
class Handoff(
    private val on: () -> Boolean,
    private val links: () -> LaptopLink?,
    private val pause: suspend (Long) -> Unit = { kotlinx.coroutines.delay(it) },
    private val retryWaitsMs: List<Long> = listOf(1_000, 3_000),
    /**
     * A fast check that a route answers at all, used while the laptop is known to be down. Without
     * it, a known outage still cost a full connect timeout per route and SDK retry (about 12 s on
     * the N30) before the phone could start answering.
     */
    private val probe: (suspend (String) -> Boolean)? = null,
) {
    @Volatile private var preferred: String? = null

    private val _state = kotlinx.coroutines.flow.MutableStateFlow(LinkState.OFF)
    val state: kotlinx.coroutines.flow.StateFlow<LinkState> = _state

    fun active(): LaptopLink? = if (on()) links() else null

    /** The routes to try, the one that last worked first. */
    fun routes(link: LaptopLink): List<String> {
        val all = listOf(link.url, USB_URL).distinct()
        val first = preferred?.takeIf { it in all } ?: return all
        return listOf(first) + (all - first)
    }

    fun keys(base: KeySource) = KeySource { p ->
        if (p == Provider.LAPTOP) active()?.token ?: base.keyFor(p) else base.keyFor(p)
    }

    fun models(base: ModelSource) = ModelSource { p ->
        if (p == Provider.LAPTOP && active() != null) LaptopLink.AUTO_MODEL else base.modelFor(p)
    }

    /** [laptopApp] is built for a route's URL; [plain] is the old laptop client. */
    fun client(plain: ChatClient, laptopApp: (String) -> ChatClient) = object : ChatClient {
        override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult {
            val link = active() ?: return plain.complete(model, messages, apiKey)
            var last: ProviderResult? = null
            // Known down (the watcher or the last request failed): one quick pass, so the phone
            // answers without waiting; the watcher brings the laptop back when it returns.
            val knownDown = _state.value == LinkState.RECONNECTING
            val tries = if (knownDown) 0 else retryWaitsMs.size
            val open = if (knownDown && probe != null) routes(link).filter { probe.invoke(it) } else routes(link)
            if (open.isEmpty()) {
                return ProviderResult.Failure(ProviderResult.Failure.Kind.UNAVAILABLE, "Could not reach the laptop")
            }
            for (attempt in 0..tries) {
                if (attempt > 0) {
                    _state.value = LinkState.RECONNECTING
                    pause(retryWaitsMs[attempt - 1])
                }
                for (url in open) {
                    val result = laptopApp(url).complete(model, messages, apiKey)
                    if (!unreachable(result)) {
                        reached(url)
                        return result
                    }
                    last = result
                }
            }
            _state.value = LinkState.RECONNECTING
            return last!!
        }
    }

    /**
     * Background check every [everyMs] while hand-off is on: [reachable] answers whether a route
     * replies at all. Runs until the caller's scope ends.
     */
    suspend fun watch(reachable: suspend (String) -> Boolean, everyMs: Long = WATCH_EVERY_MS) {
        while (true) {
            val link = active()
            if (link == null) {
                _state.value = LinkState.OFF
            } else {
                val ok = routes(link).firstOrNull { reachable(it) }
                if (ok != null) reached(ok) else _state.value = LinkState.RECONNECTING
            }
            pause(everyMs)
        }
    }

    private fun reached(url: String) {
        preferred = url
        _state.value = if (url == USB_URL) LinkState.USB else LinkState.WIFI
    }

    private fun unreachable(result: ProviderResult) = result is ProviderResult.Failure &&
        (result.kind == ProviderResult.Failure.Kind.UNAVAILABLE || result.kind == ProviderResult.Failure.Kind.NETWORK)

    companion object {
        /** The laptop app over the USB cable: the laptop runs adb reverse tcp:8770 tcp:8770. */
        const val USB_URL = "http://127.0.0.1:" + app.geeg.BuildConfig.LAPTOP_PORT
        const val WATCH_EVERY_MS = 20_000L

        /** Connect limit for [probe] checks: the laptop answers in well under 100 ms on home Wi-Fi or USB. */
        const val QUICK_PROBE_MS = 800

        /** True when anything answers HTTP at [url] within [timeoutMs] (any status counts: the server is up). */
        fun httpReachable(url: String, timeoutMs: Int = 2_000): Boolean = try {
            val c = java.net.URL("$url/v1/models").openConnection() as java.net.HttpURLConnection
            c.connectTimeout = timeoutMs
            c.readTimeout = timeoutMs
            try { c.responseCode > 0 } finally { c.disconnect() }
        } catch (e: java.io.IOException) {
            false
        }
    }
}
