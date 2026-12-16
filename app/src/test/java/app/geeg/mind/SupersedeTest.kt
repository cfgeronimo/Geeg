package app.geeg.mind

import app.geeg.tools.MemoryNotes
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SupersedeTest {
    @Test fun aChangedFactReplacesTheOldOneForTheModel() {
        // Batch 1, memory-d18: watering went from every 3 days to every 4, and Geeg still said 3.
        val memory = MemoryItems()
        val notes = FiledNotes(MemoryNotes(), memory)
        notes.add("water the plants every 3 days", 1)
        notes.add("water the plants every 4 days", 2)
        assertEquals(listOf("water the plants every 4 days"), memory.search("how often do I water the plants").map { it.text })
        // Kept, marked with when it was replaced: the Memory screen and the laptop still have it.
        val old = memory.all().single { it.text.contains("3 days") }
        assertEquals(2L, old.superseded)
        assertEquals(1, memory.current().size)
    }

    @Test fun twoPeopleWithTheSameNameAreBothKept() {
        // Batch 1, memory-d17: two Sams with different birthdays.
        val memory = MemoryItems()
        val notes = FiledNotes(MemoryNotes(), memory)
        notes.add("Sam from work's birthday is March 3", 1)
        notes.add("Sam my cousin's birthday is June 5", 2)
        assertEquals(2, memory.current().size)
        assertTrue(memory.all().all { it.current })
    }

    @Test fun onlyAnExactSubjectReplaces() {
        assertEquals(setOf("gym"), Supersede.subject("my gym is Planet Fitness"))
        assertEquals(setOf("water", "plants"), Supersede.subject("water the plants every 4 days"))
        assertNull(Supersede.subject("buy milk"))
        val items = listOf(MemoryItem(1, MemoryCategory.FACT, "my gym is Anytime", 1))
        assertEquals(1, Supersede.replaced(items, MemoryCategory.FACT, "my gym is Planet Fitness").size)
        // Another category, or the same text again, replaces nothing.
        assertEquals(0, Supersede.replaced(items, MemoryCategory.NOTE, "my gym is Planet Fitness").size)
        assertEquals(0, Supersede.replaced(items, MemoryCategory.FACT, "My gym is Anytime").size)
    }

    @Test fun theTidyUpMarksExactRepeatsAndKeepsCfgsCopy() {
        val rows = listOf(
            TidyRow(1, "FACT", "Test shelves are 40 cm deep", "seed", 10),
            TidyRow(2, "FACT", "test shelves are 40 cm deep.", "cfg", 20),
            TidyRow(3, "NOTE", "test shelves are 40 cm deep", "cfg", 30),
            TidyRow(4, "FACT", "Something else", "cfg", 40),
        )
        assertEquals(listOf(1L), MemoryTidy.repeats(rows))
    }
}
