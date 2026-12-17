package app.geeg.commands

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class CommandParserTest {

    @Test
    fun readsASpotifyCommandWithTheSong() {
        assertEquals(
            Command(CommandName.SPOTIFY_PLAY, "Hey Jude The Beatles"),
            CommandParser.parse("CMD spotify.play Hey Jude The Beatles"),
        )
    }

    @Test
    fun toleratesQuotesBackticksAndNonAsciiTitles() {
        assertEquals(Command(CommandName.MOVIE_PLAY, "Amélie"), CommandParser.parse("`CMD movie.play \"Amélie\"`"))
        assertEquals(Command(CommandName.SPOTIFY_PLAY, "Help!"), CommandParser.parse("\nCMD spotify.play Help!\n"))
    }

    @Test
    fun commandsWithoutTextIgnoreTrailingWords() {
        assertEquals(Command(CommandName.MOVIE_PAUSE, null), CommandParser.parse("CMD movie.pause"))
    }

    @Test
    fun volumeMustBe0To100() {
        assertEquals(Command(CommandName.MOVIE_VOLUME, "40"), CommandParser.parse("CMD movie.volume 40%"))
        assertNull(CommandParser.parse("CMD movie.volume 400"))
        assertNull(CommandParser.parse("CMD movie.volume loud"))
    }

    @Test
    fun anythingElseIsNotACommand() {
        assertNull(CommandParser.parse("Sure! Here is a song you might like."))
        assertNull(CommandParser.parse("CMD shell.run del *"))
        assertNull(CommandParser.parse("CMD spotify.play"))
        assertNull(CommandParser.parse("I think you mean: CMD spotify.play x"))
    }
}
