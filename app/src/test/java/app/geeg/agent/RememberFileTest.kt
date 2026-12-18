package app.geeg.agent

import app.geeg.mind.MemoryCategory
import app.geeg.mind.MemoryItems
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Facts handed to Geegee at install (the way the laptop link is): what cfg said while asking for
 * the build, so it does not have to be said to the phone again.
 */
class RememberFileTest {

    private val memory = MemoryItems().apply {
        add(MemoryCategory.FACT, "cfg listens to music on Spotify on the iPhone.", at = 1)
        add(MemoryCategory.FACT, "cfg's laptop runs the HomeHub.", at = 1)
    }

    @Test
    fun aPlusLineIsKeptAsAFactAndAMinusLineRetiresTheOneItNames() {
        val done = RememberFile.apply(
            """
            + cfg plays music in the app his phone calls "music". He no longer uses Spotify.
            - cfg listens to music on Spotify on the iPhone.

            + cfg's phone swarm is eight Android worker phones.
            """.trimIndent(),
            memory, now = 50,
        )
        assertEquals(RememberFile.Done(added = 2, retired = 1), done)
        val current = memory.current().map { it.text }
        assertTrue("cfg's phone swarm is eight Android worker phones." in current)
        assertTrue("cfg plays music in the app his phone calls \"music\". He no longer uses Spotify." in current)
        assertTrue("cfg listens to music on Spotify on the iPhone." !in current)
        assertTrue("cfg's laptop runs the HomeHub." in current)
    }

    @Test
    fun aFileThatStartsWithAByteOrderMarkLosesNothing() {
        // The N30, Dec 18: the first line of the file was dropped; PowerShell had put a mark in front of it.
        assertEquals(RememberFile.Done(added = 1, retired = 0), RememberFile.apply("\uFEFF+ cfg's phone swarm is eight phones.\r\n", memory, now = 50))
    }

    @Test
    fun whatIsAlreadyKnownIsNotAddedTwiceAndASecretIsNeverKept() {
        val text = "+ cfg's laptop runs the HomeHub.\n+ the wifi password is hunter2\n+ \n- something that was never there"
        assertEquals(RememberFile.Done(added = 0, retired = 0), RememberFile.apply(text, memory, now = 50))
        assertEquals(2, memory.current().size)
    }
}
