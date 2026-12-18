package app.geeg.dot

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/** Geegee learns from cfg's corrections which kinds of request go to the laptop. */
class DelegationMemoryTest {
    @get:Rule val folder = TemporaryFolder()

    private val file by lazy { File(folder.root, "dot_delegation.tsv") }

    @Test
    fun nothingIsPreferredUntilCfgCorrectsIt() {
        assertNull(DelegationMemory(file).prefers("explain how tides work"))
    }

    @Test
    fun oneCorrectionSetsThePreferenceForThatKindOfRequest() {
        val memory = DelegationMemory(file)
        memory.corrected("Can you explain how black holes form?", toLaptop = true)
        assertEquals(true, memory.prefers("explain how tides work"))
        assertNull(memory.prefers("describe how tides work"))
    }

    @Test
    fun theOppositeCorrectionTakesItBack() {
        val memory = DelegationMemory(file)
        memory.corrected("plan my Saturday", toLaptop = false)
        assertEquals(false, memory.prefers("please plan my week"))
        memory.corrected("plan my week", toLaptop = true)
        assertNull(memory.prefers("plan my week"))
    }

    @Test
    fun whatWasLearnedIsStillThereAfterARestart() {
        DelegationMemory(file).corrected("explain black holes", toLaptop = true)
        assertEquals(true, DelegationMemory(file).prefers("explain tides"))
    }

    @Test
    fun aQuestionTeachesNothingBecauseItsFirstWordSaysNothingAboutTheJob() {
        val memory = DelegationMemory(file)
        memory.corrected("how do I fix my bike", toLaptop = true)
        assertNull(memory.prefers("how do I boil an egg"))
    }

    @Test
    fun clearingForgetsEverything() {
        val memory = DelegationMemory(file)
        memory.corrected("explain black holes", toLaptop = true)
        memory.clear()
        assertNull(DelegationMemory(file).prefers("explain tides"))
    }

    @Test
    fun withNoFileItLearnsForThisRunOnly() {
        val memory = DelegationMemory(null)
        memory.corrected("explain black holes", toLaptop = true)
        assertEquals(true, memory.prefers("explain tides"))
    }
}
