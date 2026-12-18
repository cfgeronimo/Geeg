package app.geeg.agent

import app.geeg.tools.InstalledApp
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * cfg, Dec 18: "open any app from what I say, not from a sent command". Until then only "open X",
 * "launch X" and "start X" opened an app; anything said another way went to the model as chat.
 */
class AppAskTest {

    private val apps = listOf(
        InstalledApp("YouTube", "com.google.android.youtube"),
        InstalledApp("YT Music", "com.google.android.apps.youtube.music"),
        InstalledApp("Metrolist", "com.metrolist.music"),
        InstalledApp("Chrome", "com.android.chrome"),
        InstalledApp("Discord", "com.discord"),
        InstalledApp("Photos", "com.google.android.apps.photos"),
        InstalledApp("Settings", "com.android.settings"),
        InstalledApp("Bitwarden", "com.x8bit.bitwarden"),
        InstalledApp("Pokémon GO", "com.nianticlabs.pokemongo"),
        InstalledApp("Gmail", "com.google.android.gm"),
        InstalledApp("Maps", "com.google.android.apps.maps"),
        InstalledApp("Calculator", "com.oneplus.calculator"),
        InstalledApp("Camera", "com.oplus.camera"),
        InstalledApp("Google Play Store", "com.android.vending"),
    )

    private fun app(said: String): String? = (AppAsk.find(said, apps) as? Wanted.App)?.app?.packageName
    private fun kind(said: String): AppKind? = (AppAsk.find(said, apps) as? Wanted.Kind)?.kind

    @Test
    fun anAppIsOpenedHoweverItIsAskedFor() {
        mapOf(
            "open youtube" to "com.google.android.youtube",
            "Pull up YouTube for me." to "com.google.android.youtube",
            "can you bring up discord" to "com.discord",
            "hey geegee, fire up chrome real quick" to "com.android.chrome",
            "take me to settings" to "com.android.settings",
            "switch over to chrome" to "com.android.chrome",
            "hop on discord" to "com.discord",
            "i want to check discord real quick" to "com.discord",
            "let me see my photos" to "com.google.android.apps.photos",
            "I need to get into Bitwarden" to "com.x8bit.bitwarden",
            "go to youtube" to "com.google.android.youtube",
            "let's open the calculator app" to "com.oneplus.calculator",
            "launch pokemon go" to "com.nianticlabs.pokemongo",
        ).forEach { (said, pkg) -> assertEquals(said, pkg, app(said)) }
    }

    @Test
    fun anAppsNameAloneOpensIt() {
        assertEquals("com.google.android.youtube", app("YouTube"))
        assertEquals("com.discord", app("discord please"))
        assertEquals("com.x8bit.bitwarden", app("the bitwarden app"))
    }

    @Test
    fun whatAnAppIsForNamesItToo() {
        // The phone knows which app is its mail app or its browser; the words only say which kind.
        assertEquals(AppKind.EMAIL, kind("open my email"))
        assertEquals(AppKind.BROWSER, kind("pull up the browser"))
        assertEquals(AppKind.MESSAGES, kind("let me see my texts"))
        assertEquals(AppKind.MUSIC, kind("open music"))
        assertEquals(AppKind.MUSIC, kind("music"))
        assertEquals(AppKind.PHOTOS, kind("show me my pictures"))
        assertEquals(AppKind.APP_STORE, kind("open up the play store"))
        // A real app of that name wins over the kind.
        assertEquals("com.google.android.apps.maps", app("open maps"))
    }

    /** cfg's N30 (Dec 18) shows its apps under names of his own: YouTube is "yt", Discord "disc", his music app "music". */
    private val renamed = listOf(
        InstalledApp("yt", "com.google.android.youtube"),
        InstalledApp("YT Music", "com.google.android.apps.youtube.music"),
        InstalledApp("music", "com.metrolist.music"),
        InstalledApp("spotify", "com.spotify.music"),
        InstalledApp("disc", "com.discord"),
        InstalledApp("ig", "com.instagram.android"),
        InstalledApp("encryption", "com.x8bit.bitwarden"),
        InstalledApp("pogo", "com.nianticlabs.pokemongo"),
        InstalledApp("whale-ai", "com.deepseek.chat"),
        InstalledApp("gmail", "com.google.android.gm"),
    )

    private fun renamedApp(said: String): Pair<String, String>? =
        (AppAsk.find(said, renamed) as? Wanted.App)?.let { it.app.packageName to it.name }

    @Test
    fun anAppIsFoundByItsRealNameWhenThePhoneShowsItUnderAnother() {
        // The second value is the name handed to the open tool: the phone's own when that was said, else cfg's word.
        assertEquals("com.google.android.youtube" to "youtube", renamedApp("pull up youtube for me"))
        assertEquals("com.google.android.youtube" to "yt", renamedApp("open yt"))
        assertEquals("com.google.android.youtube" to "youtube", renamedApp("YouTube"))
        assertEquals("com.google.android.apps.youtube.music" to "youtube music", renamedApp("open youtube music"))
        assertEquals("com.discord" to "discord", renamedApp("i want to check discord"))
        assertEquals("com.instagram.android" to "instagram", renamedApp("open instagram"))
        assertEquals("com.x8bit.bitwarden" to "bitwarden", renamedApp("bring up bitwarden"))
        assertEquals("com.nianticlabs.pokemongo" to "pokemon go", renamedApp("launch pokemon go"))
        assertEquals("com.deepseek.chat" to "deepseek", renamedApp("open deepseek"))
        // An app the phone itself calls "music" is the music app, before any guess at a kind.
        assertEquals("com.metrolist.music" to "music", renamedApp("open music"))
        assertEquals("com.metrolist.music" to "music", renamedApp("music"))
    }

    @Test
    fun aPackageIsOnlyTakenForANameThatIsItsOwn() {
        // "music" is in three package names here, "chat" and "android" name nothing in particular.
        assertNull(PackageNames.find("music", renamed.filter { it.label != "music" }))
        assertNull(PackageNames.find("chat", renamed))
        assertNull(PackageNames.find("android", renamed))
        assertNull(PackageNames.find("go", renamed))
        assertEquals("com.google.android.gm", PackageNames.find("gmail", listOf(InstalledApp("post", "com.google.android.gm")))?.packageName)
        assertEquals("com.metrolist.music", PackageNames.find("metrolist", renamed)?.packageName)
    }

    @Test
    fun talkAboutAnAppIsNotAskingForIt() {
        listOf(
            "what is discord", "is youtube down", "how do i use chrome", "i like youtube", "why is discord so slow",
            "tell me about photos of mars", "should i get bitwarden", "discord was down yesterday",
        ).forEach { assertNull(it, AppAsk.find(it, apps)) }
    }

    @Test
    fun wordsThatOnlyMightMeanAnAppNeedTheAppsRealName() {
        // "show me", "check", "go to" are said about many things; they open an app only when one is named outright.
        listOf("show me the weather", "check the time", "go to sleep", "let me see", "open", "show me how to tie a tie", "run my morning routine", "start a timer for 5 minutes")
            .forEach { assertNull(it, AppAsk.find(it, apps)) }
        // A slip of the tongue is forgiven after a word that can only mean "open".
        assertEquals("com.discord", app("open discor"))
        assertNull(AppAsk.find("check discor", apps))
        // A name heard as two words is still the app's real name.
        assertEquals("com.x8bit.bitwarden", app("check bit warden"))
    }
}
