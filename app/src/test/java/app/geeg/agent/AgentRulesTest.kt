package app.geeg.agent

import app.geeg.tools.InstalledApp
import app.geeg.tools.ToolCall
import app.geeg.tools.ToolRules
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The rule table with the agent switch on, and that nothing changes with it off. */
class AgentRulesTest {

    private val apps = listOf(
        InstalledApp("YouTube", "com.google.android.youtube"),
        InstalledApp("Metrolist", "com.metrolist.music"),
        InstalledApp("Discord", "com.discord"),
        InstalledApp("Settings", "com.android.settings"),
    )
    private val on = ToolRules(agent = { true }, apps = { apps })
    private val off = ToolRules(apps = { apps })

    @Test
    fun ordinarySpeechOpensAnApp() {
        assertEquals(ToolCall("app.open", mapOf("name" to "Discord")), on.match("can you pull up discord for me"))
        assertEquals(ToolCall("app.open", mapOf("name" to "YouTube")), on.match("youtube"))
        assertEquals(ToolCall("app.open", mapOf("name" to "music")), on.match("open music"))
        // "take me to" is also how directions are asked for: an app's own name decides.
        assertEquals(ToolCall("app.open", mapOf("name" to "Settings")), on.match("take me to settings"))
        assertEquals("maps.directions", on.match("take me to the airport")?.tool)
    }

    @Test
    fun anAppThePhoneShowsUnderAnotherNameIsAskedForByItsRealOne() {
        val renamed = ToolRules(agent = { true }, apps = { listOf(InstalledApp("yt", "com.google.android.youtube"), InstalledApp("disc", "com.discord")) })
        assertEquals(ToolCall("app.open", mapOf("name" to "youtube")), renamed.match("pull up youtube for me"))
        assertEquals(ToolCall("app.open", mapOf("name" to "yt")), renamed.match("open yt"))
    }

    @Test
    fun playGoesToTheMusicAppAndVideosToYouTube() {
        assertEquals(ToolCall("music.play"), on.match("play music"))
        assertEquals(ToolCall("music.play", mapOf("query" to "Hey Jude by the Beatles")), on.match("play Hey Jude by the Beatles"))
        assertEquals(ToolCall("music.play", mapOf("query" to "Blinding Lights", "player" to "spotify")), on.match("play Blinding Lights on Spotify"))
        assertEquals(ToolCall("music.use", mapOf("player" to "Auxio")), on.match("use Auxio for music"))
        assertEquals(ToolCall("youtube.play", mapOf("query" to "how to tie a bowline")), on.match("look up how to tie a bowline on youtube"))
        assertEquals(ToolCall("youtube.play", mapOf("query" to "fixing a leaky tap")), on.match("find me a video about fixing a leaky tap"))
        // One breath for two steps: the app and what to play in it.
        assertEquals(ToolCall("music.play", mapOf("query" to "kanye west")), on.match("Open music and play kanye west"))
        assertEquals(ToolCall("youtube.play", mapOf("query" to "lofi beats")), on.match("open youtube and search for lofi beats"))
        // Films and shows stay with the media server.
        assertNull(on.match("play a movie"))
    }

    @Test
    fun aTaskInsideAnAppIsNotTakenForAnAppOfThatName() {
        // It is a job for the worker (the conductor hands it on); with the agent off the old answer stays.
        assertNull(on.match("open chrome and search for cheap phones"))
        assertNull(ToolRules(agent = { true }, apps = { listOf(InstalledApp("Chrome", "com.android.chrome")) }).match("open chrome search for cheap phones"))
        assertEquals(ToolCall("app.open", mapOf("name" to "chrome and search for cheap phones")), off.match("open chrome and search for cheap phones"))
    }

    @Test
    fun theRulesHearARequestThatStartsWithGeegeesName() {
        assertEquals(ToolCall("time.now"), on.match("hey geegee, what time is it"))
        assertEquals(ToolCall("time.now"), off.match("Hey Geegee what time is it?"))
        assertEquals(ToolCall("time.now"), off.match("hey geeg what time is it"))
    }

    @Test
    fun withTheAgentOffTheTableIsAsItWas() {
        assertEquals(ToolCall("spotify.play", mapOf("query" to "Hey Jude")), off.match("play Hey Jude"))
        assertEquals(ToolCall("web.search", mapOf("query" to "how to tie a bowline on youtube")), off.match("look up how to tie a bowline on youtube"))
        assertEquals("maps.directions", off.match("take me to settings")?.tool)
        assertNull(off.match("pull up discord"))
        assertNull(off.match("youtube"))
    }
}
