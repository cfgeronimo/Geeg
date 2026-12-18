package app.geeg.agent

import app.geeg.tools.InstalledApp
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** cfg, Dec 18: "play music" opens the music app he uses, not Spotify ("I no longer use Spotify"). */
class MusicPickTest {

    private val spotify = InstalledApp("Spotify", "com.spotify.music")
    private val metrolist = InstalledApp("Metrolist", "com.metrolist.music")
    private val ytMusic = InstalledApp("YT Music", "com.google.android.apps.youtube.music")
    private val youtube = InstalledApp("YouTube", "com.google.android.youtube")
    private val auxio = InstalledApp("Auxio", "org.oxycblt.auxio")

    @Test
    fun theAppCfgChoseIsUsedWhileItIsInstalled() {
        assertEquals(auxio, MusicPick.pick(listOf(spotify, metrolist, auxio), chosen = "org.oxycblt.auxio"))
        assertEquals(metrolist, MusicPick.pick(listOf(spotify, metrolist), chosen = "org.oxycblt.auxio"))
    }

    @Test
    fun anAppCalledMusicComesFirst() {
        val music = InstalledApp("Music", "com.example.player")
        assertEquals(music, MusicPick.pick(listOf(spotify, ytMusic, music), chosen = null))
    }

    @Test
    fun spotifyAndPlainYouTubeAreTheLastResort() {
        assertEquals(metrolist, MusicPick.pick(listOf(youtube, spotify, ytMusic, metrolist), chosen = null))
        assertEquals(ytMusic, MusicPick.pick(listOf(youtube, spotify, ytMusic), chosen = null))
        assertEquals(spotify, MusicPick.pick(listOf(youtube, spotify), chosen = null))
        assertNull(MusicPick.pick(emptyList(), chosen = null))
    }

    @Test
    fun aPlayerNamedInTheRequestIsFoundByItsName() {
        val players = listOf(youtube, spotify, ytMusic, metrolist)
        assertEquals(spotify, MusicPick.named("spotify", players))
        assertEquals(ytMusic, MusicPick.named("youtube music", players))
        assertEquals(ytMusic, MusicPick.named("YT Music", players))
        assertEquals(metrolist, MusicPick.named("metrolist", players))
        assertNull(MusicPick.named("tidal", players))
    }

    @Test
    fun whatToPlayIsReadFromTheRequest() {
        assertEquals(MusicAsk(null, null), MusicAsk.parse("play music"))
        assertEquals(MusicAsk(null, null), MusicAsk.parse("put on some tunes"))
        assertEquals(MusicAsk("Hey Jude by the Beatles", null), MusicAsk.parse("play Hey Jude by the Beatles"))
        assertEquals(MusicAsk("some lofi beats", null), MusicAsk.parse("i wanna listen to some lofi beats"))
        assertEquals(MusicAsk("Blinding Lights", "spotify"), MusicAsk.parse("play Blinding Lights on Spotify"))
        assertEquals(MusicAsk("the new Kendrick album", "yt music"), MusicAsk.parse("put on the new Kendrick album in YT Music"))
        // cfg on the N30, Dec 18: "Open music and play kanye west" was taken for an app called "music and play kanye west".
        assertEquals(MusicAsk("kanye west", null), MusicAsk.parse("Open music and play kanye west"))
        assertEquals(MusicAsk("some jazz", "spotify"), MusicAsk.parse("open spotify and play some jazz"))
        assertEquals(MusicAsk(null, null), MusicAsk.parse("open the music app and play something"))
        assertEquals(MusicAsk("Hey Jude", "yt music"), MusicAsk.parse("go to YT Music and put on Hey Jude"))
        // Films, shows and YouTube are other tools' work.
        assertNull(MusicAsk.parse("play the next episode"))
        assertNull(MusicAsk.parse("play a movie"))
        assertNull(MusicAsk.parse("play lofi beats on youtube"))
        assertNull(MusicAsk.parse("what music do you like"))
    }
}
