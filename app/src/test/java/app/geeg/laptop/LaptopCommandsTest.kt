package app.geeg.laptop

import app.geeg.commands.Command
import app.geeg.commands.CommandName
import app.geeg.commands.CommandResult
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Films, shows and the media server run on the Geeg Laptop app when it is linked (COMMANDS.md section 15). */
class LaptopCommandsTest {

    private var reply: Pair<Int, String>? = 200 to """{"ok":true,"output":"Playing Alien on the Apple TV.","command":"movie.play"}"""
    private val sent = mutableListOf<String>()
    private val laptop = LaptopCommands { body -> sent += body; reply }

    @Test
    fun whatCfgSaidGoesAsTextAndTheLaptopsSentenceComesBack() = runTest {
        assertEquals("Playing Alien on the Apple TV.", laptop.said("play the movie Alien"))
        assertEquals("""{"text":"play the movie Alien"}""", sent.single())
    }

    @Test
    fun withNoLaptopOrNoCommandSeenThePhoneCarriesOn() = runTest {
        reply = null
        assertNull(laptop.said("play a movie"))
        assertNull(laptop.named(Command(CommandName.MOVIE_PAUSE, null)))
        reply = 400 to """{"ok":false,"error":"not a command"}"""
        assertNull(laptop.said("tell me about the film Alien"))
    }

    @Test
    fun aFailureOnTheLaptopIsSaidPlainly() = runTest {
        reply = 200 to """{"ok":false,"output":"The Apple TV didn't start the film."}"""
        assertEquals("The Apple TV didn't start the film.", laptop.said("play the movie Alien"))
        assertEquals(CommandResult.Failed("The Apple TV didn't start the film."), laptop.named(Command(CommandName.MOVIE_PLAY, "alien")))
        reply = 401 to ""
        assertEquals("The laptop did not accept Geeg's token.", laptop.said("pause the movie"))
    }

    @Test
    fun fixedCommandsGoByNameAndUseTheLaptopsWords() = runTest {
        assertEquals(CommandResult.Done("Playing Alien on the Apple TV."), laptop.named(Command(CommandName.MOVIE_PLAY, "alien")))
        assertEquals("""{"name":"movie.play","arg":"alien"}""", sent.single())
        reply = 200 to """{"ok":true}"""
        assertEquals(CommandResult.Done("Paused the film."), laptop.named(Command(CommandName.MOVIE_PAUSE, null)))
    }

    @Test
    fun onlyFilmShowAndMediaServerRequestsCount() {
        listOf("play a movie", "pause the movie", "what was I watching", "is the media server up", "play the next episode", "watch Alien")
            .forEach { assertTrue(it, LaptopCommands.isMedia(it)) }
        listOf("play Hey Jude", "pause the music", "what's 15 percent of 80", "write a short plan for a beach day", "show me my notes")
            .forEach { assertFalse(it, LaptopCommands.isMedia(it)) }
    }
}
