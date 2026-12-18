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

/** Posts a chat-completions request with OkHttp. A network failure is code 0. */
class OkBrainHttp : BrainHttp {
    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .callTimeout(150, TimeUnit.SECONDS)
        .build()

    override suspend fun post(url: String, key: String?, body: String): HttpReply = withContext(Dispatchers.IO) {
        runCatching {
            val request = Request.Builder().url(url)
                .post(body.toRequestBody(JSON))
                .header("Content-Type", "application/json")
                .apply { if (!key.isNullOrEmpty()) header("Authorization", "Bearer $key") }
                .build()
            client.newCall(request).execute().use { r -> HttpReply(r.code, r.body?.string().orEmpty()) }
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
 * The free brain's switches and keys, as its settings page and the brain itself read them. The
 * switch is one of the assistant's own ([app.geeg.assist.AssistSettings.freeBrain]); the keys are
 * kept like every other key (encrypted, [app.geeg.keys.ApiKeyStore]) and are never shown again.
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
        val saved: Set<FreeProvider> = emptySet(),
        val sight: ScreenSight = ScreenSight.PUBLIC,
    )

    private val prefs = context.getSharedPreferences("geeg_agent", Context.MODE_PRIVATE)

    suspend fun on(): Boolean = switches.get().freeBrain

    fun keyless(): Boolean = prefs.getBoolean(KEYLESS, keylessAtFirst)

    /** Which apps' screens the free brain may read while it works in them. */
    fun sight(): ScreenSight = runCatching { ScreenSight.valueOf(prefs.getString(SIGHT, null) ?: ScreenSight.PUBLIC.name) }.getOrDefault(ScreenSight.PUBLIC)

    fun setSight(value: ScreenSight) = prefs.edit().putString(SIGHT, value.name).apply()

    suspend fun key(provider: FreeProvider): String? = withContext(Dispatchers.IO) { runCatching { keys.get(name(provider))?.value }.getOrNull() }

    suspend fun state(): State = State(on(), keyless(), FreeProvider.entries.filter { !it.keyless && !key(it).isNullOrBlank() }.toSet(), sight())

    suspend fun setOn(value: Boolean) = switches.set(switches.get().copy(freeBrain = value))

    fun setKeyless(value: Boolean) = prefs.edit().putBoolean(KEYLESS, value).apply()

    /** Saves [text] as the key of [provider]; an empty text removes it. */
    suspend fun saveKey(provider: FreeProvider, text: String) = withContext(Dispatchers.IO) {
        val key = text.trim()
        runCatching { if (key.isEmpty()) keys.clear(name(provider)) else keys.set(name(provider), app.geeg.keys.ApiKey(key)) }
        Unit
    }

    private fun name(provider: FreeProvider) = "FREE_${provider.name}"

    private companion object {
        const val KEYLESS = "brain_keyless"
        const val SIGHT = "brain_sight"
    }
}
