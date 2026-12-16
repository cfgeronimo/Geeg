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
        const val DEFAULT_URL = "http://192.168.1.7:8770"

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

/**
 * While hand-off is on and a link is saved, the router's Laptop provider means the Geeg Laptop app:
 * its URL, its phone token and the [LaptopLink.AUTO_MODEL] model. Otherwise everything is as before
 * (the old hub URL, the Laptop key and model from Settings).
 */
class Handoff(private val on: () -> Boolean, private val links: () -> LaptopLink?) {

    fun active(): LaptopLink? = if (on()) links() else null

    fun keys(base: KeySource) = KeySource { p ->
        if (p == Provider.LAPTOP) active()?.token ?: base.keyFor(p) else base.keyFor(p)
    }

    fun models(base: ModelSource) = ModelSource { p ->
        if (p == Provider.LAPTOP && active() != null) LaptopLink.AUTO_MODEL else base.modelFor(p)
    }

    /** [laptopApp] is built for a link's URL; [plain] is the old laptop client. */
    fun client(plain: ChatClient, laptopApp: (String) -> ChatClient) = object : ChatClient {
        override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult {
            val link = active() ?: return plain.complete(model, messages, apiKey)
            return laptopApp(link.url).complete(model, messages, apiKey)
        }
    }
}
