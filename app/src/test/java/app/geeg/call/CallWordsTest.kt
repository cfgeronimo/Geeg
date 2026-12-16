package app.geeg.call

import org.junit.Assert.assertEquals
import org.junit.Test

class CallWordsTest {
    @Test
    fun spelledLettersBecomeOneWord() {
        assertEquals("PST.", CallWords.tidy("P. s. t."))
        assertEquals("Use EST please", CallWords.tidy("Use E S T please"))
        assertEquals("TST.", CallWords.tidy("T. s. t."))
    }

    @Test
    fun ordinaryWordsAndSingleLettersAreLeftAlone() {
        assertEquals("Yes, T.", CallWords.tidy("Yes, T."))
        assertEquals("Plan B is fine", CallWords.tidy("Plan B is fine"))
        assertEquals("Can I a sec", CallWords.tidy("Can I a sec"))
        assertEquals("What time is it?", CallWords.tidy("What time is it?"))
    }

    @Test
    fun cfgsCommonWordsAreFixed() {
        assertEquals("Find out today's Pokémon GO events.", CallWords.tidy("Find out today's Pokemon Bill events."))
        assertEquals("Pokémon GO events this week", CallWords.tidy("pokemon go events this week"))
        assertEquals("Open Spotify", CallWords.tidy("Open spot a fy"))
        assertEquals("Play it on Jellyfin", CallWords.tidy("Play it on jelly fin"))
    }

    @org.junit.Test
    fun aClippedFirstWordIsPutBack() {
        assertEquals("What time is it?", CallWords.tidy("Time is it?"))
        assertEquals("What's the weather today", CallWords.tidy("weather today"))
        // Only at the start of a line.
        assertEquals("I asked what time is it", CallWords.tidy("I asked what time is it"))
    }
}
