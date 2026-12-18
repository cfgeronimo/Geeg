package app.geeg.agent

import app.geeg.tools.InstalledApp
import app.geeg.tools.NamedApp

/**
 * Finds an app by its real name when the phone shows it under another one. cfg's N30 (Dec 18)
 * lists YouTube as "yt", Discord as "disc" and Bitwarden as "encryption", so "pull up YouTube"
 * matched no app's label. An app's package name still says what it is: com.google.android.youtube,
 * com.discord, com.x8bit.bitwarden.
 */
object PackageNames {
    /** Parts of a package name that say where an app comes from or what it runs on. */
    private val PLATFORM = setOf(
        "com", "org", "net", "io", "app", "apps", "android", "google", "mobile", "client", "free", "pro", "lite", "activity", "main",
        "ui", "launcher", "dev", "me", "eu", "de", "co", "uk", "us", "inc", "official", "release", "debug", "beta", "application",
        "androidtv", "phone", "tablet", "service", "services", "core", "lib", "sdk",
    )

    /** Words that say what an app is for, not which app it is: never a name on their own. */
    private val KIND = setOf(
        "music", "chat", "video", "videos", "player", "browser", "camera", "gallery", "mail", "email", "messaging", "messages", "calendar",
        "contacts", "dialer", "clock", "calculator", "files", "filemanager", "settings", "store", "maps", "photos", "wallet", "home", "play",
        "studio", "kids", "plus", "manager", "tools", "wear", "tv",
    )

    /** Names whose package says something else. */
    private val KNOWN = mapOf(
        "gmail" to "com.google.android.gm",
        "playstore" to "com.android.vending",
        "googleplay" to "com.android.vending",
        "googlemaps" to "com.google.android.apps.maps",
        "googlephotos" to "com.google.android.apps.photos",
        "youtubemusic" to "com.google.android.apps.youtube.music",
        "ytmusic" to "com.google.android.apps.youtube.music",
        "googlemeet" to "com.google.android.apps.tachyon",
        "googlewallet" to "com.google.android.apps.walletnfcrel",
        "messenger" to "com.facebook.orca",
        "tiktok" to "com.zhiliaoapp.musically",
        "signal" to "org.thoughtcrime.securesms",
        "twitter" to "com.twitter.android",
        "claude" to "com.anthropic.claude",
    )

    /** The one app whose package is named [spoken] ("pokemon go" is com.nianticlabs.pokemongo); null for none or several. */
    fun find(spoken: String, apps: List<InstalledApp>): InstalledApp? {
        val key = Said.norm(spoken).replace(" ", "")
        if (key.length < MIN_LETTERS) return null
        KNOWN[key]?.let { pkg -> apps.firstOrNull { it.packageName == pkg }?.let { return it } }
        if (key in PLATFORM || key in KIND) return null
        val ranked = apps.distinctBy { it.packageName }.map { it to rank(key, it.packageName) }.filter { it.second > 0 }
        val top = ranked.maxOfOrNull { it.second } ?: return null
        return ranked.filter { it.second == top }.singleOrNull()?.first
    }

    /** 3: the package's own last word; 2: its last two words together ("youtube" + "music"); 1: one of its words; 0: none. */
    private fun rank(key: String, packageName: String): Int {
        val own = packageName.lowercase().split('.').filter { it.isNotEmpty() && it !in PLATFORM }
        return when {
            own.lastOrNull() == key -> 3
            own.size >= 2 && own.takeLast(2).joinToString("") == key -> 2
            key in own -> 1
            else -> 0
        }
    }

    private const val MIN_LETTERS = 3
}

/** The names an app answers to beyond the one the phone shows: what it is for, and its real name. */
object AppNames {
    /** [defaultFor] gives the phone's app for a kind ([AppKind]'s name), as [app.geeg.tools.Apps.defaultFor] does. */
    fun resolve(name: String, installed: List<InstalledApp>, defaultFor: (String) -> InstalledApp?): NamedApp? {
        AppKind.named(name)?.let { kind -> defaultFor(kind.name)?.let { return NamedApp(it, it.label) } }
        // Found by its real name: that is the name cfg used, so it is the one said back.
        return PackageNames.find(name, installed)?.let { NamedApp(it, name.trim()) }
    }
}
