package app.geeg.agent

import android.app.SearchManager
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.MediaStore
import app.geeg.tools.InstalledApp
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/**
 * The agent's media tools on Android: no screen is driven. A song is asked for with Android's own
 * "play from search" intent, a video and a link are opened by their address.
 */
class AndroidMediaApps(private val context: Context) : MediaApps {

    override fun players(): List<InstalledApp> {
        val pm = context.packageManager
        return pm.queryIntentActivities(Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH), 0)
            .map { InstalledApp(it.activityInfo.applicationInfo.loadLabel(pm).toString(), it.activityInfo.packageName) }
            .distinctBy { it.packageName }
    }

    override fun playFromSearch(packageName: String, query: String): Boolean = start(
        Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH)
            .setPackage(packageName)
            .putExtra(SearchManager.QUERY, query)
            .putExtra(MediaStore.EXTRA_MEDIA_FOCUS, "vnd.android.cursor.item/*"),
    )

    override fun open(packageName: String): Boolean =
        context.packageManager.getLaunchIntentForPackage(packageName)?.let(::start) ?: false

    override fun view(uri: String, packageName: String?): Boolean =
        start(Intent(Intent.ACTION_VIEW, Uri.parse(uri)).apply { if (packageName != null) setPackage(packageName) })

    override fun installed(packageName: String): Boolean =
        runCatching { context.packageManager.getPackageInfo(packageName, 0) }.isSuccess

    private fun start(intent: Intent): Boolean = try {
        context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        true
    } catch (e: ActivityNotFoundException) {
        false
    } catch (e: SecurityException) {
        false
    }
}

/** The chosen music app, in the app's own preferences (files of this app only). */
class PrefsMusicChoice(context: Context) : MusicChoice {
    private val prefs = context.getSharedPreferences("geeg_agent", Context.MODE_PRIVATE)
    override fun get(): String? = prefs.getString(KEY, null)
    override fun set(packageName: String) = prefs.edit().putString(KEY, packageName).apply()

    private companion object {
        const val KEY = "music_app"
    }
}

/** Fetches a page with the given headers. Pages over [MAX_BYTES] are cut; a failed fetch is null. */
class OkPageHttp : PageHttp {
    private val client = OkHttpClient.Builder()
        // The public web only: nothing inside cfg's home network is ever read for a job.
        .dns(PublicDns())
        .addNetworkInterceptor(PublicOnly)
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .callTimeout(25, TimeUnit.SECONDS)
        .build()

    override suspend fun get(url: String, headers: Map<String, String>): String? = withContext(Dispatchers.IO) {
        runCatching {
            val request = Request.Builder().url(url).apply { headers.forEach { (k, v) -> header(k, v) } }.build()
            client.newCall(request).execute().use { r ->
                if (!r.isSuccessful) return@use null
                val source = r.body?.source() ?: return@use null
                source.request(MAX_BYTES)
                source.buffer.clone().readString(minOf(source.buffer.size, MAX_BYTES), Charsets.UTF_8)
            }
        }.getOrNull()
    }

    private companion object {
        const val MAX_BYTES = 3_000_000L
    }
}

/** Sends a model service its request with OkHttp. A network failure is code 0. */
class OkBrainHttp : BrainHttp {
    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        // A strong model thinking a write-up through can take minutes before its first word.
        .readTimeout(240, TimeUnit.SECONDS)
        .callTimeout(300, TimeUnit.SECONDS)
        .build()

    override suspend fun send(url: String, headers: Map<String, String>, body: String?): HttpReply = withContext(Dispatchers.IO) {
        runCatching {
            val request = Request.Builder().url(url)
                .apply { if (body == null) get() else post(body.toRequestBody(JSON)).header("Content-Type", "application/json") }
                .apply { headers.forEach { (name, value) -> header(name, value) } }
                .build()
            client.newCall(request).execute().use { r ->
                HttpReply(r.code, r.body?.string().orEmpty(), r.header("Retry-After")?.trim()?.toLongOrNull())
            }
        }.getOrElse { HttpReply(0, "") }
    }

    private companion object {
        val JSON = "application/json; charset=utf-8".toMediaType()
    }
}

/**
 * The web for a larger job, without a key: DuckDuckGo's lite page to search, and Jina's reader
 * (r.jina.ai) to turn a page into plain text, with the page itself as the fallback. Only the
 * search words and the addresses of public pages go out.
 */
class AndroidWeb(private val http: PageHttp) : Web {
    override suspend fun search(query: String, limit: Int): List<app.geeg.tools.WebSearch.Hit> {
        val html = http.get(app.geeg.tools.WebSearch.url(query), BROWSER) ?: return emptyList()
        return app.geeg.tools.WebSearch.parse(html, limit)
    }

    override suspend fun read(url: String, maxChars: Int): String? {
        val clean = http.get("https://r.jina.ai/$url", mapOf("Accept" to "text/plain"))?.let(Pages::fromReader)?.takeIf { it.length >= MIN_CHARS }
            ?: http.get(url, BROWSER)?.let(Pages::fromHtml)?.takeIf { it.length >= MIN_CHARS }
            ?: return null
        return clean.take(maxChars)
    }

    private companion object {
        const val MIN_CHARS = 200
        val BROWSER = mapOf(
            "User-Agent" to "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
            "Accept-Language" to "en-US,en;q=0.9",
        )
    }
}

/**
 * The cloud brain's switches, keys and cfg's pick, as its settings page and the brain itself read
 * them. The switch is one of the assistant's own ([app.geeg.assist.AssistSettings.freeBrain]); the
 * keys are kept like every other key (encrypted, [app.geeg.keys.ApiKeyStore]) and are never shown
 * again.
 */
class BrainSetup(
    private val keys: app.geeg.keys.ApiKeyStore,
    private val switches: app.geeg.assist.AssistSettingsStore,
    context: Context,
    /** Whether the service that needs no account may be used before cfg has touched its switch. */
    private val keylessAtFirst: Boolean = false,
) {
    data class State(
        val on: Boolean = false,
        val keyless: Boolean = false,
        val saved: Set<BrainProvider> = emptySet(),
        val sight: ScreenSight = ScreenSight.PUBLIC,
        /** The service cfg picked; null = automatic. */
        val picked: BrainProvider? = null,
        /** The model cfg chose for a service; one without an entry uses its own picks. */
        val models: Map<BrainProvider, String> = emptyMap(),
    ) {
        /** The services that can be asked right now: a key is saved, or none is needed and those are allowed. */
        val usable: List<BrainProvider> get() = BrainProvider.entries.filter { if (it.keyless) keyless else it in saved }
    }

    private val prefs = context.getSharedPreferences("geeg_agent", Context.MODE_PRIVATE)
    private val files = context.filesDir

    suspend fun on(): Boolean = switches.get().freeBrain

    fun keyless(): Boolean = prefs.getBoolean(KEYLESS, keylessAtFirst)

    /** Which apps' screens the cloud brain may read while it works in them. */
    fun sight(): ScreenSight = runCatching { ScreenSight.valueOf(prefs.getString(SIGHT, null) ?: ScreenSight.PUBLIC.name) }.getOrDefault(ScreenSight.PUBLIC)

    fun setSight(value: ScreenSight) = prefs.edit().putString(SIGHT, value.name).apply()

    suspend fun key(provider: BrainProvider): String? = withContext(Dispatchers.IO) { runCatching { keys.get(name(provider))?.value }.getOrNull() }

    /** cfg's pick, with the model he chose for that service. */
    fun choice(): BrainChoice? =
        prefs.getString(PICKED, null)?.let { saved -> BrainProvider.entries.firstOrNull { it.name == saved } }?.let { BrainChoice(it, model(it)) }

    /** [provider] null = automatic. */
    fun setChoice(provider: BrainProvider?) = prefs.edit().apply { if (provider == null) remove(PICKED) else putString(PICKED, provider.name) }.apply()

    fun model(provider: BrainProvider): String? = prefs.getString(MODEL + provider.name, null)?.takeIf { it.isNotBlank() }

    /** [id] null = the service's own picks for each kind of work. */
    fun setModel(provider: BrainProvider, id: String?) =
        prefs.edit().apply { if (id.isNullOrBlank()) remove(MODEL + provider.name) else putString(MODEL + provider.name, id) }.apply()

    suspend fun state(): State = State(
        on(), keyless(), BrainProvider.entries.filter { !it.keyless && !key(it).isNullOrBlank() }.toSet(), sight(),
        picked = choice()?.provider,
        models = BrainProvider.entries.mapNotNull { p -> model(p)?.let { p to it } }.toMap(),
    )

    suspend fun setOn(value: Boolean) = switches.set(switches.get().copy(freeBrain = value))

    fun setKeyless(value: Boolean) = prefs.edit().putBoolean(KEYLESS, value).apply()

    /** Saves [text] as the key of [provider]; an empty text removes it. */
    suspend fun saveKey(provider: BrainProvider, text: String) = withContext(Dispatchers.IO) {
        val key = text.trim()
        runCatching { if (key.isEmpty()) keys.clear(name(provider)) else keys.set(name(provider), app.geeg.keys.ApiKey(key)) }
        // A service whose key is gone is no longer cfg's pick.
        if (key.isEmpty() && choice()?.provider == provider) setChoice(null)
        Unit
    }

    /**
     * Takes in the link to a service on the laptop, left once by tools/geegee-claude-link.ps1 in the
     * app's own files (no other app can write there): {"key": "<token>@<address>"}. It is saved like a
     * key, encrypted, and the file goes. True when a link was saved.
     */
    suspend fun importHomeLink(file: java.io.File = java.io.File(files, HOME_LINK_FILE), provider: BrainProvider = BrainProvider.PLAN): Boolean = withContext(Dispatchers.IO) {
        if (!file.isFile) return@withContext false
        val key = runCatching { org.json.JSONObject(file.readText()).optString("key") }.getOrDefault("")
        file.delete()
        if (HomeLink.parse(key) == null) return@withContext false
        runCatching { keys.set(name(provider), app.geeg.keys.ApiKey(key.trim())) }.isSuccess
    }

    /**
     * The laptop said where it is on the home network today, in a signed answer over a way that still worked
     * (the cable, say): when that is not what the link has, the link moves with it. True when it moved.
     */
    suspend fun moveHome(provider: BrainProvider, addresses: List<String>): Boolean = withContext(Dispatchers.IO) {
        if (!provider.home) return@withContext false
        val moved = key(provider)?.let(HomeLink::parse)?.movedTo(addresses) ?: return@withContext false
        runCatching { keys.set(name(provider), app.geeg.keys.ApiKey(moved.key)) }.isSuccess
    }

    /** Where the laptop of a linked home service is ("192.168.1.30:8780"), for its page; never the token. */
    suspend fun homeAddresses(provider: BrainProvider): List<String> = if (provider.home) HomeLink.where(key(provider)) else emptyList()

    /** Kept from when every service here was a free one. */
    private fun name(provider: BrainProvider) = "FREE_${provider.name}"

    companion object {
        /** The one-time link file in the app's own files folder. */
        const val HOME_LINK_FILE = "claude_plan_link.json"
        private const val KEYLESS = "brain_keyless"
        private const val SIGHT = "brain_sight"
        private const val PICKED = "brain_picked"
        private const val MODEL = "brain_model_"
    }
}
