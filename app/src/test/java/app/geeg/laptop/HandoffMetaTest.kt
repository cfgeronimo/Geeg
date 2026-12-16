package app.geeg.laptop

import org.junit.Assert.assertEquals
import org.junit.Test

class HandoffMetaTest {
    @Test
    fun difficultyGrowsWithTheWork() {
        assertEquals(0, HandoffMeta.difficulty("what's the capital of Peru"))
        assertEquals(1, HandoffMeta.difficulty("tell me about the moon and then also tell me about mars"))
        assertEquals(2, HandoffMeta.difficulty("write a plan for the garage shelves"))
        assertEquals(2, HandoffMeta.difficulty("debug this code"))
        assertEquals(3, HandoffMeta.difficulty("research standing desks, then compare the top three, and finally write a report on them"))
    }

    @Test
    fun theRequestCarriesKindDifficultyAndCall() {
        assertEquals(mapOf("kind" to "QUICK_ANSWER", "difficulty" to 0, "call" to true), HandoffMeta.forRequest("hi there", call = true))
    }

    @Test
    fun whoAnsweredAndWhoChecked() {
        assertEquals("L1 qwen3.5-9b", HandoffMeta.answeredBy("L1 qwen3.5-9b", "L1", null))
        assertEquals("L1 qwen3.5-9b, checked by Claude", HandoffMeta.answeredBy("L1 qwen3.5-9b", null, "Claude"))
        assertEquals("P2 qwen3.5-2b", HandoffMeta.answeredBy("qwen3.5-2b", "P2", ""))
    }
}
