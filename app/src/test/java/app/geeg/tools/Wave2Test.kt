package app.geeg.tools

import java.time.Clock
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class Wave2Test {
    private val zone = ZoneId.of("America/Los_Angeles")
    private val clock = Clock.fixed(Instant.parse("2026-12-15T17:30:00Z"), zone)

    private val played = ArrayList<String>()
    private val music = object : MusicApp { override fun playFromSearch(query: String): Boolean { played += query; return true } }

    private val urls = ArrayList<String>()
    private val http = Http { url ->
        urls += url
        when {
            "duckduckgo" in url -> DDG
            "geocoding" in url -> """{"results":[{"name":"Austin","latitude":30.27,"longitude":-97.74}]}"""
            "forecast" in url -> """{"current":{"temperature_2m":71.4,"weather_code":2},"daily":{"temperature_2m_max":[78.2,64.0],"temperature_2m_min":[55.1,48.9],"precipitation_probability_max":[40,90],"weather_code":[2,63]}}"""
            else -> null
        }
    }
    private val location = object : Location { override fun lastKnown() = Place("here", 34.0, -118.2) }

    private val events = ArrayList<Event>()
    private val calendar = object : Calendar {
        override fun between(fromMillis: Long, toMillis: Long) = events.filter { it.startMillis in fromMillis until toMillis }
        override fun add(title: String, startMillis: Long, endMillis: Long): Boolean { events += Event(title, startMillis, endMillis, false, null); return true }
    }

    private val calls = ArrayList<String>()
    private val texts = ArrayList<Pair<String, String>>()
    private val phone = object : Phone {
        override fun contacts() = listOf(Contact("Mom", "+15550001"), Contact("Sam Lee", "+15550002"), Contact("Sam Ortiz", "+15550003"), Contact("Jordan Park", "+15550004"))
        override fun call(number: String): Boolean { calls += number; return true }
        override fun text(number: String, message: String): Boolean { texts += number to message; return true }
    }

    private val replies = ArrayList<Pair<String, String>>()
    private val notifications = object : Notifications {
        override fun current() = listOf(
            PhoneNotification("Messages", "Jordan Park", "Running late", "k1", true),
            PhoneNotification("Gmail", "Your receipt", "", "k2", false),
            PhoneNotification("Geeg", "Listening", "", "k3", false),
        )
        override fun reply(key: String, message: String): Boolean { replies += key to message; return true }
        override fun dismissAll() = true
    }
    private val notes = MemoryNotes()

    private val registry = ToolRegistry(Wave2.tools(clock, music, http, location, calendar, phone, notifications, notes))
    private val runner = ToolRunner(registry, ToolRules()) { _, _ -> null }

    private fun say(s: String) = runBlocking { runner.handle(s) }
    private fun spoken(s: String) = (say(s) as ToolRunner.Outcome.Ran).result.spoken
    private fun ms(day: Int, h: Int, m: Int = 0) = LocalDate.of(2026, 12, day).atTime(h, m).atZone(zone).toInstant().toEpochMilli()

    @Test fun spotifyPlaysOnThePhone() {
        assertEquals("Playing hey jude by the beatles on Spotify.", spoken("play hey jude by the beatles"))
        assertEquals(listOf("hey jude by the beatles"), played)
    }

    @Test fun whenNoSongCanBeTappedGeegSaysSoInsteadOfClaimingItPlays() = runBlocking {
        // On the N30 Spotify showed its search page and played nothing while Geeg said "Playing Hey Jude".
        val stuck = object : MusicApp {
            override fun playFromSearch(query: String) = true
            override suspend fun playFirstSong(query: String) = false
        }
        val r = SpotifyPlay(stuck).run(mapOf("query" to "Hey Jude"))
        assertFalse(r.ok)
        assertEquals("I opened Spotify's search for Hey Jude, but couldn't start a song. Tap one to play it.", r.spoken)
    }

    @Test fun theFirstSongIsPickedFromSpotifyResultsNotAnArtistOrPlaylist() {
        assertEquals(1, SpotifyResults.firstSong(listOf("Artist", "Song • The Beatles", "Song • Wilson Pickett")))
        assertEquals(0, SpotifyResults.firstSong(listOf("Song • The Beatles", "Playlist • Spotify")))
        assertEquals(null, SpotifyResults.firstSong(listOf("Playlist • Spotify • Made for you", "Artist")))
    }

    @Test fun webSearchSpeaksTheTopSnippetAndKeepsLinks() {
        val r = (say("search for tallest building in the world") as ToolRunner.Outcome.Ran).result
        assertEquals("The Burj Khalifa in Dubai is the tallest building at 828 m.", r.spoken)
        assertTrue(r.screen.contains("https://en.wikipedia.org/wiki/Burj_Khalifa"))
        assertFalse(r.screen.contains("y.js"))
        say("search for tallest building in the world")
        assertEquals(1, urls.count { "duckduckgo" in it })
    }

    @Test fun weatherHereNamedAndTomorrow() {
        assertEquals("It's 71 and partly cloudy. High 78, low 55, 40 percent chance of rain.", spoken("what's the weather"))
        assertEquals("It's 71 and partly cloudy in Austin. High 78, low 55, 40 percent chance of rain.", spoken("weather in Austin"))
        assertEquals("Tomorrow: rainy, high 64, low 49.", spoken("will it rain tomorrow"))
    }

    @Test fun calendarReadsAndAdds() {
        assertEquals("Nothing on the calendar today.", spoken("what's on my calendar"))
        events += Event("Dentist", ms(15, 14), ms(15, 15), false, null)
        events += Event("Standup", ms(15, 10), ms(15, 10, 15), false, null)
        assertEquals("2 things today: Standup at 10:00 AM; Dentist at 2:00 PM.", spoken("what do i have today"))
        val add = runBlocking { runner.runCall(ToolCall("calendar.add", mapOf("title" to "Gym", "date" to "tomorrow", "time" to "6 pm"))) }
        assertTrue((add as ToolRunner.Outcome.Ran).result.spoken.startsWith("Added Gym on Wednesday, December 16 at 6:00 PM."))
        assertEquals(ms(16, 18), events.last().startMillis)
    }

    @Test fun callsAndTextsAlwaysAskAndNeverGuessBetweenTwo() {
        val ask = say("call mom")
        assertTrue(ask is ToolRunner.Outcome.NeedsYes)
        assertTrue(calls.isEmpty())
        assertEquals("Calling Mom.", spoken("yes"))
        assertEquals(listOf("+15550001"), calls)

        // Two Sams: Geeg asks which one straight away, before any "yes or no" question.
        assertEquals("Which sam: Sam Lee or Sam Ortiz?", (say("call sam") as ToolRunner.Outcome.Cancelled).spoken)
        assertFalse(runner.waitingForYes)
        assertEquals(1, calls.size)

        say("text Jordan saying on my way")
        assertTrue(say("no") is ToolRunner.Outcome.Cancelled)
        assertTrue(texts.isEmpty())
        say("text Jordan saying on my way")
        assertEquals("Sent to Jordan Park.", spoken("yes"))
        assertEquals(listOf("+15550004" to "on my way"), texts)
    }

    @Test fun notificationsReadSkipBlockedAndReplyAsks() {
        assertEquals("2 notifications. Messages: Jordan Park — Running late. Gmail: Your receipt.", spoken("read my notifications"))
        assertTrue(say("reply saying ok see you soon") is ToolRunner.Outcome.NeedsYes)
        assertEquals("Replied to Jordan Park.", spoken("yes"))
        assertEquals(listOf("k1" to "ok see you soon"), replies)
    }

    @Test fun notesRememberFindAndForgetWithAYes() {
        assertEquals("Got it, I'll remember that.", spoken("remember the garage code is 4421"))
        assertEquals("Got it, I'll remember that.", spoken("remember that sam likes oat milk"))
        // cfg, Dec 16: secrets are never stored, and say so.
        assertEquals(app.geeg.mind.Secrets.REFUSAL, spoken("remember my bank PIN is 4417"))
        assertEquals("the garage code is 4421", spoken("what did i tell you about the garage"))
        assertTrue(say("forget the garage code") is ToolRunner.Outcome.NeedsYes)
        assertEquals("Forgot: the garage code is 4421. $FORGOT_NOTE", spoken("yes"))
        assertEquals("I don't have anything saved about that.", spoken("what did i tell you about the garage"))
    }

    companion object {
        val DDG = """
            <div class="result"><a rel="nofollow" class="result__a" href="https://duckduckgo.com/y.js?ad_domain=x">Ad</a>
            <a class="result__snippet" href="#">Buy now</a></div>
            <div class="result"><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fen.wikipedia.org%2Fwiki%2FBurj_Khalifa&amp;rut=1">Burj <b>Khalifa</b> - Wikipedia</a>
            <a class="result__snippet" href="#">The <b>Burj Khalifa</b> in Dubai is the tallest building at 828&nbsp;m.</a></div>
            <div class="result"><a rel="nofollow" class="result__a" href="https://example.com/tall">Tall list</a>
            <a class="result__snippet" href="#">A list.</a></div>
        """.trimIndent()
    }
}
