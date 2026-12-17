package app.geeg.playlist

import app.geeg.playlist.PlaylistPlanner.Found
import app.geeg.playlist.PlaylistPlanner.Idea
import app.geeg.playlist.TasteProfile.Signal
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PlaylistTest {
    private var time = 0L
    private val taste = TasteProfile(now = { time })
    private val planner = PlaylistPlanner(taste)

    @Test fun tasteLearnsAndFades() {
        taste.record(Signal.TOP_ARTIST, "Frank Ocean")
        taste.record(Signal.SKIPPED, "Nickelback", "Photograph")
        assertEquals(listOf("frank ocean"), taste.topArtists())
        time += 60 * TasteProfile.DAY
        assertEquals(2.0, taste.artistScore("Frank Ocean"), 0.01)
        assertTrue(taste.recentlySkipped("Photograph", "Nickelback"))
    }

    @Test fun bansNeverFade() {
        taste.record(Signal.BANNED, "Crazy Frog")
        time += 3650 * TasteProfile.DAY
        assertTrue(taste.isBanned("Axel F", "Crazy Frog"))
    }

    @Test fun planDropsBannedSkippedRepeatsAndCapsArtists() {
        taste.record(Signal.BANNED, "Crazy Frog")
        taste.record(Signal.SKIPPED, "SZA", "Kill Bill")
        val ideas = listOf(
            Idea("Axel F", "Crazy Frog"), Idea("Kill Bill", "SZA"), Idea("Snooze", "SZA"),
            Idea("Snooze", "sza"), Idea("A", "Drake"), Idea("B", "Drake"), Idea("C", "Drake"), Idea("D", "Drake"),
        )
        val plan = planner.plan(ideas, size = 10)
        assertEquals(listOf("Snooze", "A", "B", "C"), plan.picks.map { it.title })
        assertEquals("banned", plan.dropped[Idea("Axel F", "Crazy Frog")])
        assertEquals("skipped recently", plan.dropped[Idea("Kill Bill", "SZA")])
        assertEquals("duplicate", plan.dropped[Idea("Snooze", "sza")])
        assertEquals("too many by this artist", plan.dropped[Idea("D", "Drake")])
    }

    @Test fun planMixesFavouritesWithNewFinds() {
        listOf("A1", "A2", "A3", "A4").forEach { taste.record(Signal.TOP_ARTIST, it) }
        val ideas = listOf("A1", "A2", "A3", "A4", "N1", "N2", "N3").map { Idea("song $it", it) }
        val picks = planner.plan(ideas, size = 6, newShare = 0.34).picks
        assertEquals(6, picks.size)
        assertEquals(2, picks.count { it.artist.startsWith("N") })
        assertFalse(picks.take(1).any { it.artist.startsWith("N") })
    }

    @Test fun bestMatchSkipsKaraokeAndCoversAndWrongArtists() {
        val idea = Idea("Hey Jude", "The Beatles")
        val results = listOf(
            Found("Hey Jude (Karaoke Version)", "The Beatles", "u1", 90),
            Found("Hey Jude", "Wilson Pickett", "u2", 60),
            Found("Hey Jude - Remastered 2015", "The Beatles", "u3", 80),
            Found("Hey Jude", "The Beatles", "u4", 70),
        )
        assertEquals("u4", planner.bestMatch(idea, results)?.uri)
        assertNull(planner.bestMatch(idea, results.take(2)))
    }
}

class MusicRequestTest {
    @Test fun queueDefaultsToTenSongs() {
        assertEquals(MusicRequest(MusicRequest.Mode.QUEUE, "chill R&B", 10), MusicRequest.parse("queue up some chill R&B"))
    }

    @Test fun queueWithANumberAndALikeVibe() {
        assertEquals(MusicRequest(MusicRequest.Mode.QUEUE, "like Redbone", 5), MusicRequest.parse("Hey Geeg, queue 5 songs like Redbone for me"))
        assertEquals(3, MusicRequest.parse("queue up a couple of 80s synth songs")?.count)
    }

    @Test fun playlistWithAName() {
        assertEquals(
            MusicRequest(MusicRequest.Mode.PLAYLIST, "90s hip hop", 25, "Gym"),
            MusicRequest.parse("make me a playlist of 90s hip hop called Gym"),
        )
    }

    @Test fun otherRequestsAreNotOurs() {
        assertNull(MusicRequest.parse("play Hey Jude"))
        assertNull(MusicRequest.parse("what's the weather"))
    }
}

class QueueRepeatTest {
    @Test fun aQueueSkipsWhatWasJustHeard() {
        val taste = TasteProfile(now = { 0L })
        taste.record(Signal.PLAYED, "SZA", "Snooze")
        val ideas = listOf(Idea("Snooze", "SZA"), Idea("Good Days", "SZA"))
        assertEquals(listOf("Good Days"), PlaylistPlanner(taste).plan(ideas, size = 10, skipRecentlyPlayed = true).picks.map { it.title })
        assertEquals(2, PlaylistPlanner(taste).plan(ideas, size = 10).picks.size)
    }
}
