package app.geeg.mind

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class IntentionsTest {
    private var clock = 0L
    private var home = false
    private val memory = MemoryItems()
    private val intentions = Intentions(memory, { clock }, { home }, gapMillis = 1_000)

    @Test
    fun remindsOnceWhenTheConditionHolds() {
        assertEquals("Okay, I'll remind you to call the plumber when you're home.", intentions.capture("Remind me to call the plumber when I get home."))
        assertEquals("Okay, I'll remind you to check the oil next time we talk.", intentions.capture("next time we talk, remind me to check the oil"))
        assertNull(intentions.capture("remind me to call mom at 5"))

        assertTrue(intentions.due().isEmpty())
        clock = 2_000
        assertEquals(listOf("check the oil"), intentions.due())
        assertTrue(intentions.due().isEmpty())
        home = true
        assertEquals(listOf("call the plumber"), intentions.due())
        assertTrue(memory.all().isEmpty())
    }

    @Test
    fun plansShowUpAsTheirOwnCategory() {
        intentions.capture("remind me to water the plants when I'm home")
        assertEquals(MemoryCategory.PLAN, memory.all().single().category)
        val mind = Mind(MemoryProjects(), null, { 1L }, memory)
        assertEquals("Your plans: When home: water the plants.", mind.handle("show my plans"))
    }
}
