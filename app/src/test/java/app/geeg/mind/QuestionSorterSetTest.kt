package app.geeg.mind

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Plan 7.12b: a labelled set of 60 made-up questions for the question sorter. Every label must
 * hold; a new rule that breaks one shows up here. Nothing in it is about a real person.
 */
class QuestionSorterSetTest {
    private val none = listOf(
            "what's the weather",
            "what's the weather like tomorrow",
            "call Sam Sample",
            "text Sam Sample I'm late",
            "open the camera",
            "play some jazz",
            "set a timer for ten minutes",
            "set an alarm for 7",
            "turn the volume up",
            "what time is it",
            "15 percent of 80",
            "what's 12 times 7",
            "how many days until christmas",
            "hi",
            "thanks",
            "never mind",
            "write a plan for a beach day",
            "tell me a joke",
            "what is the capital of France",
            "who wrote Dune",
            "how do I reset my router",
            "how should we cook rice",
            "explain how a heat pump works",
            "translate good morning to Spanish",
            "remember that the test garage code is 4421",
            "turn on the flashlight",
            "what's the battery at",
            "skip this song",
            "how tall is Mount Everest",
            "why is the sky blue",
    )
    private val quick = listOf(
            "where's my passport",
            "what is our wifi password",
            "who is my dentist",
            "what's my test garage code",
            "where did I park",
            "what do you know about Sam Sample",
            "do you remember the paint colour",
            "what do you remember about the beach day",
            "did I ever mention a dentist",
            "have we talked about oat milk",
            "which shelf did we pick",
            "what was the plumber I used",
            "remind me what the paint colour was",
            "hey geeg, what do you know about my coffee order",
            "when is my pretend beach day",
    )
    private val deep = listOf(
            "what did I decide about the test shelves",
            "what did we decide about the trip",
            "when did I order the brackets",
            "when did we talk about the garage",
            "what did I say the last time about the shelves",
            "what do you know about everything I planned",
            "do you remember the first time I mentioned Sam",
            "what have I said so far about the beach day",
            "did I ever say how long ago I moved",
            "what did I tell you about all my plans",
            "have we decided what changed with the shelves",
            "what did I mention before that about paint",
            "do you remember what I used to drink",
            "what do you know about the history of the garage project",
            "remind me what I decided, and when did I decide it",
    )

    @Test
    fun everyLabelledQuestionIsSortedAsLabelled() {
        assertEquals(60, none.size + quick.size + deep.size)
        val wrong = (none.map { it to LaptopRecall.Look.NONE } + quick.map { it to LaptopRecall.Look.QUICK } + deep.map { it to LaptopRecall.Look.DEEP })
            .filter { (q, want) -> LaptopRecall.sort(q) != want }
            .map { (q, want) -> "$q: wanted $want, got ${LaptopRecall.sort(q)}" }
        assertTrue(wrong.joinToString("\n"), wrong.isEmpty())
    }
}
