package app.geeg.agent

import app.geeg.tools.AppOpen
import app.geeg.tools.Apps
import app.geeg.tools.InstalledApp
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AgentToolsTest {

    private val spotify = InstalledApp("Spotify", "com.spotify.music")
    private val metrolist = InstalledApp("Metrolist", "com.metrolist.music")
    private val auxio = InstalledApp("Auxio", "org.oxycblt.auxio")
    private val youtube = InstalledApp("YouTube", YouTubePlay.APP)

    private class FakeMedia(private val players: List<InstalledApp>, private val youtubeApp: Boolean = true) : MediaApps {
        val played = mutableListOf<Pair<String, String>>()
        val opened = mutableListOf<String>()
        val viewed = mutableListOf<Pair<String, String?>>()
        var answersPlay = true

        override fun players() = players
        override fun playFromSearch(packageName: String, query: String): Boolean = answersPlay.also { if (it) played += packageName to query }
        override fun open(packageName: String): Boolean = true.also { opened += packageName }
        override fun view(uri: String, packageName: String?): Boolean = true.also { viewed += uri to packageName }
        override fun installed(packageName: String) = if (packageName == YouTubePlay.APP) youtubeApp else players.any { it.packageName == packageName }
    }

    private class Remembered(var packageName: String? = null) : MusicChoice {
        override fun get() = packageName
        override fun set(packageName: String) { this.packageName = packageName }
    }

    private fun video(id: String, title: String, views: String, length: String) =
        """{"videoRenderer":{"videoId":"$id","title":{"runs":[{"text":"$title"}]},"ownerText":{"runs":[{"text":"Knot Master"}]},"viewCountText":{"simpleText":"$views"},"lengthText":{"simpleText":"$length"}}}"""

    private val results = """<script>var ytInitialData = {"contents":[${video("short000001", "bowline #shorts", "9,000,000 views", "0:20")},${video("good0000001", "How to Tie a Bowline Knot", "813,110 views", "3:40")}]};</script>"""

    // ---------- music ----------

    @Test
    fun aSongIsFoundAndPlayedInTheMusicAppNotInSpotify() = runTest {
        val media = FakeMedia(listOf(spotify, youtube, metrolist))
        val result = MusicPlay(media, Remembered()).run(mapOf("query" to "Hey Jude by the Beatles"))
        assertTrue(result.ok)
        assertEquals(listOf("com.metrolist.music" to "Hey Jude by the Beatles"), media.played)
        assertEquals("Playing Hey Jude by the Beatles in Metrolist.", result.spoken)
    }

    @Test
    fun playMusicAloneStartsTheMusicApp() = runTest {
        val media = FakeMedia(listOf(spotify, metrolist))
        val result = MusicPlay(media, Remembered()).run(emptyMap())
        assertEquals(listOf("com.metrolist.music" to ""), media.played)
        assertEquals("Playing music in Metrolist.", result.spoken)
    }

    @Test
    fun anAppThePhoneSimplyCallsMusicIsSpokenOfAsTheMusicApp() = runTest {
        // cfg's N30 shows his music app as "music": "Playing Hey Jude in music" would sound wrong.
        val media = FakeMedia(listOf(spotify, InstalledApp("music", "com.metrolist.music")))
        assertEquals("Playing Hey Jude in your music app.", MusicPlay(media, Remembered()).run(mapOf("query" to "Hey Jude")).spoken)
        assertEquals(listOf("com.metrolist.music" to "Hey Jude"), media.played)
    }

    @Test
    fun anAppThatWillNotStartPlayingIsAtLeastOpened() = runTest {
        val media = FakeMedia(listOf(metrolist)).apply { answersPlay = false }
        val result = MusicPlay(media, Remembered()).run(emptyMap())
        assertTrue(result.ok)
        assertEquals(listOf("com.metrolist.music"), media.opened)
        assertEquals("Opening Metrolist.", result.spoken)
    }

    @Test
    fun aPlayerNamedInTheRequestIsUsedForThatRequestOnly() = runTest {
        val media = FakeMedia(listOf(spotify, metrolist))
        val choice = Remembered()
        MusicPlay(media, choice).run(mapOf("query" to "Blinding Lights", "player" to "spotify"))
        MusicPlay(media, choice).run(mapOf("query" to "Clair de Lune"))
        assertEquals(listOf("com.spotify.music" to "Blinding Lights", "com.metrolist.music" to "Clair de Lune"), media.played)
    }

    @Test
    fun theAppCfgSaysToUseForMusicIsKept() = runTest {
        val media = FakeMedia(listOf(spotify, metrolist, auxio))
        val choice = Remembered()
        assertEquals("Okay, music plays in Auxio from now on.", MusicUse(media, choice).run(mapOf("player" to "auxio")).spoken)
        MusicPlay(media, choice).run(mapOf("query" to "Clair de Lune"))
        assertEquals(listOf("org.oxycblt.auxio" to "Clair de Lune"), media.played)
        assertFalse(MusicUse(media, choice).run(mapOf("player" to "tidal")).ok)
    }

    @Test
    fun withNoMusicAppItSaysSo() = runTest {
        val result = MusicPlay(FakeMedia(emptyList()), Remembered()).run(mapOf("query" to "anything"))
        assertFalse(result.ok)
        assertEquals("I can't find a music app on this phone.", result.spoken)
    }

    // ---------- YouTube ----------

    @Test
    fun theBestVideoIsPlayedInTheYouTubeApp() = runTest {
        val media = FakeMedia(emptyList())
        var asked: String? = null
        val result = YouTubePlay({ url, _ -> asked = url; results }, media).run(mapOf("query" to "how to tie a bowline knot"))
        assertTrue(result.ok)
        assertEquals(YouTubeResults.url("how to tie a bowline knot"), asked)
        assertEquals(listOf("vnd.youtube:good0000001" to YouTubePlay.APP), media.viewed)
        assertEquals("Playing How to Tie a Bowline Knot, by Knot Master, on YouTube.", result.spoken)
    }

    @Test
    fun withoutTheYouTubeAppTheVideoOpensAsALink() = runTest {
        val media = FakeMedia(emptyList(), youtubeApp = false)
        YouTubePlay({ _, _ -> results }, media).run(mapOf("query" to "how to tie a bowline knot"))
        assertEquals(listOf<Pair<String, String?>>("https://www.youtube.com/watch?v=good0000001" to null), media.viewed)
    }

    @Test
    fun whenTheResultsCannotBeReadYouTubeOpensOnTheSearchItself() = runTest {
        val media = FakeMedia(emptyList())
        val result = YouTubePlay({ _, _ -> "<html>Before you continue</html>" }, media).run(mapOf("query" to "sourdough starter"))
        assertTrue(result.ok)
        assertEquals(listOf(YouTubeResults.url("sourdough starter") to YouTubePlay.APP), media.viewed)
        assertEquals("I couldn't pick one myself, so YouTube is open on the results for sourdough starter.", result.spoken)
    }

    @Test
    fun withoutTheNetNothingOpens() = runTest {
        val media = FakeMedia(emptyList())
        val result = YouTubePlay({ _, _ -> null }, media).run(mapOf("query" to "sourdough starter"))
        assertFalse(result.ok)
        assertTrue(media.viewed.isEmpty())
    }

    // ---------- links and kinds of app ----------

    @Test
    fun onlyAWebAddressIsOpenedAsALink() = runTest {
        val media = FakeMedia(emptyList())
        assertTrue(LinkOpen(media).run(mapOf("url" to "https://example.com/phones/budget?id=7")).ok)
        listOf("file:///sdcard/secret.txt", "javascript:alert(1)", "intent://scan/#Intent;scheme=zxing;end", "content://sms/inbox", "example").forEach {
            assertFalse(it, LinkOpen(media).run(mapOf("url" to it)).ok)
        }
        assertEquals(listOf<Pair<String, String?>>("https://example.com/phones/budget?id=7" to null), media.viewed)
    }

    @Test
    fun theOpenToolTakesAKindOfAppWhenItIsToldWhichWordsAreKinds() = runTest {
        val gmail = InstalledApp("Gmail", "com.google.android.gm")
        val launched = mutableListOf<String>()
        val apps = object : Apps {
            override fun installed() = listOf(gmail, metrolist)
            override fun launch(packageName: String) = true.also { launched += packageName }
            override fun forceStop(packageName: String) = false
            override fun defaultFor(kind: String) = when (kind) { "EMAIL" -> gmail; "MUSIC" -> metrolist; else -> null }
        }
        val open = AppOpen(apps) { name, installed -> AppNames.resolve(name, installed, apps::defaultFor) }
        assertEquals("Opening Gmail.", open.run(mapOf("name" to "email")).spoken)
        assertEquals("Opening Metrolist.", open.run(mapOf("name" to "music")).spoken)
        assertEquals(listOf("com.google.android.gm", "com.metrolist.music"), launched)
        // As before when no other names are given.
        assertEquals("I can't find an app called music.", AppOpen(apps).run(mapOf("name" to "music")).spoken)
    }

    @Test
    fun theOpenToolFindsAnAppByItsRealNameAndSaysTheNameCfgUsed() = runTest {
        val launched = mutableListOf<String>()
        val apps = object : Apps {
            override fun installed() = listOf(InstalledApp("yt", "com.google.android.youtube"), InstalledApp("disc", "com.discord"))
            override fun launch(packageName: String) = true.also { launched += packageName }
            override fun forceStop(packageName: String) = false
        }
        val open = AppOpen(apps) { name, installed -> AppNames.resolve(name, installed, apps::defaultFor) }
        assertEquals("Opening youtube.", open.run(mapOf("name" to "youtube")).spoken)
        assertEquals("Opening yt.", open.run(mapOf("name" to "yt")).spoken)
        assertEquals(listOf("com.google.android.youtube", "com.google.android.youtube"), launched)
    }
}
