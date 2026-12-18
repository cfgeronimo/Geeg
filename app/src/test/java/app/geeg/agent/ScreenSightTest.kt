package app.geeg.agent

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** cfg, Dec 18: which apps the free brain may see is his to choose; public apps to start with. */
class ScreenSightTest {

    private val browser = "com.android.chrome"
    private val youtube = "com.google.android.youtube"
    private val shop = "com.amazon.mShop.android.shopping"
    private val game = "com.nianticlabs.pokemongo"
    private val private = listOf(
        "com.google.android.gm", "dev.octoshrimpy.quik.fdroid.sms", "com.discord", "com.x8bit.bitwarden", "com.beemdevelopment.aegis",
        "com.google.android.apps.walletnfcrel", "com.instagram.android", "com.chase.sig.android", "com.google.android.apps.messaging",
    )

    @Test
    fun publicAppsOnlyShowsTheBrainBrowsersShopsVideoAndMusic() {
        listOf(browser, youtube, shop, "com.metrolist.music", "com.android.settings").forEach { assertTrue(it, ScreenSight.PUBLIC.allows(it)) }
        assertFalse(ScreenSight.PUBLIC.allows(game))
        private.forEach { assertFalse(it, ScreenSight.PUBLIC.allows(it)) }
    }

    @Test
    fun everythingButPrivateAppsStillNeverShowsMessagesMailPasswordsOrMoney() {
        assertTrue(ScreenSight.MOST.allows(game))
        assertTrue(ScreenSight.MOST.allows(browser))
        private.forEach { assertFalse(it, ScreenSight.MOST.allows(it)) }
        // The phone's own mail or SMS app counts by what it is, whatever its package is called.
        assertFalse(ScreenSight.MOST.allows("org.example.post", kind = "EMAIL"))
        assertFalse(ScreenSight.MOST.allows("org.example.talk", kind = "MESSAGES"))
    }

    @Test
    fun noScreenReadingShowsNothing() {
        (private + listOf(browser, youtube, shop, game)).forEach { assertFalse(it, ScreenSight.NONE.allows(it)) }
    }
}
