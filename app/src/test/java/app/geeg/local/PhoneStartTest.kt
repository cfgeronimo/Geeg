package app.geeg.local

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/** What the phone's model read of its system prompt is kept on disk, one file per model and context size. */
class PhoneStartTest {

    @get:Rule
    val dir = TemporaryFolder()

    private fun model(name: String, bytes: Int): File = File(dir.root, name).apply { writeBytes(ByteArray(bytes)) }

    @Test
    fun theSameModelGetsTheSameFileEveryTime() {
        val gemma = model("gemma.gguf", 10)
        val first = PhoneStart.file(dir.root, gemma, 4096)
        assertEquals(first, PhoneStart.file(dir.root, gemma, 4096))
        assertEquals(dir.root, first.parentFile)
        assertTrue(first.name.startsWith("start-") && first.name.endsWith(".bin"))
    }

    @Test
    fun whatOneModelReadIsNeverGivenToAnother() {
        val gemma = model("gemma.gguf", 10)
        val kept = PhoneStart.file(dir.root, gemma, 4096)
        // Another model, the same model with more room, and a file of the same name that was replaced.
        assertNotEquals(kept, PhoneStart.file(dir.root, model("qwen.gguf", 10), 4096))
        assertNotEquals(kept, PhoneStart.file(dir.root, gemma, 8192))
        assertNotEquals(kept, PhoneStart.file(dir.root, model("gemma.gguf", 11), 4096))
    }

    @Test
    fun onlyOtherStartFilesAreStale() {
        val keep = File(dir.root, "start-aaaa.bin").apply { writeText("x") }
        val old = File(dir.root, "start-bbbb.bin").apply { writeText("x") }
        val half = File(dir.root, "start-cccc.bin.tmp").apply { writeText("x") }
        File(dir.root, "notes.txt").writeText("x")

        assertEquals(setOf(old, half), PhoneStart.stale(dir.root, keep).toSet())
    }
}
