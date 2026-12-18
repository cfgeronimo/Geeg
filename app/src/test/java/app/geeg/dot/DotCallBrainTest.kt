package app.geeg.dot

import app.geeg.call.CallBrain
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** In a Geegee call the conductor is asked first; the model only talks when the turn is left to it. */
class DotCallBrainTest {

    private val history = listOf(ChatMessage(ChatMessage.Role.USER, "research the best e-bikes"))
    private var asked = 0
    private var warmed = 0
    private val model = object : CallBrain {
        override suspend fun reply(history: List<ChatMessage>, onText: (String) -> Unit): String {
            asked++
            listOf("Here's ", "my take.").forEach(onText)
            return "Here's my take."
        }

        override suspend fun warmUp() {
            warmed++
        }
    }

    private suspend fun turn(turn: Turn): Pair<String, List<String>> {
        val pieces = mutableListOf<String>()
        val whole = DotCallBrain(model) { turn }.reply(history) { pieces += it }
        return whole to pieces
    }

    @Test
    fun whatTheConductorSaysIsTheWholeAnswerAndTheModelIsNotAsked() = runTest {
        val (whole, pieces) = turn(Turn.Said("On it. I'll tell you when it's done."))
        assertEquals("On it. I'll tell you when it's done.", whole)
        assertEquals(listOf("On it. I'll tell you when it's done."), pieces)
        assertEquals(0, asked)
    }

    @Test
    fun aLeadIsSaidFirstAndThenTheModelAnswers() = runTest {
        val (whole, pieces) = turn(Turn.Lead("I can't reach the laptop, so here's my own take."))
        assertEquals("I can't reach the laptop, so here's my own take. Here's my take.", whole)
        assertEquals(listOf("I can't reach the laptop, so here's my own take. ", "Here's ", "my take."), pieces)
        assertEquals(1, asked)
    }

    @Test
    fun aJobThePhoneDoesItselfReachesTheModelWithTheOrderToDoItNow() = runTest {
        // On the N30 (Dec 18) the phone's model answered "research ..." with "I'll look into it" and nothing else.
        var asked: List<ChatMessage>? = null
        val model = CallBrain { history, _ -> asked = history; "Heat pumps are efficient." }
        val earlier = listOf(ChatMessage(ChatMessage.Role.USER, "hi"), ChatMessage(ChatMessage.Role.ASSISTANT, "Hey."))
        val turn = earlier + ChatMessage(ChatMessage.Role.USER, "can you research heat pumps for me")

        DotCallBrain(model) { Turn.Own("research heat pumps for me") }.reply(turn) {}

        assertEquals(earlier, asked!!.dropLast(1))
        assertEquals(ChatMessage(ChatMessage.Role.USER, "research heat pumps for me\n" + DotPrompt.DO_NOW), asked!!.last())
    }

    @Test
    fun aLeadCanAlsoHandTheJobToTheModelToDoNow() = runTest {
        var asked: List<ChatMessage>? = null
        val model = CallBrain { history, onText -> asked = history; onText("Sure."); "Sure." }
        val pieces = mutableListOf<String>()
        val whole = DotCallBrain(model) { Turn.Lead("The laptop isn't linked yet, so I'll take this one myself.", doNow = "compare two phones") }
            .reply(history) { pieces += it }

        assertEquals("The laptop isn't linked yet, so I'll take this one myself. Sure.", whole)
        assertEquals("compare two phones\n" + DotPrompt.DO_NOW, asked!!.last().text)
    }

    @Test
    fun aTurnTheConductorPassesGoesToTheModelUntouched() = runTest {
        val (whole, pieces) = turn(Turn.Pass)
        assertEquals("Here's my take.", whole)
        assertEquals(listOf("Here's ", "my take."), pieces)
    }

    @Test
    fun theConductorSeesTheSameHistoryTheModelWould() = runTest {
        var seen: List<ChatMessage>? = null
        DotCallBrain(model) { seen = it; Turn.Pass }.reply(history) {}
        assertEquals(history, seen)
    }

    @Test
    fun aConductorThatBreaksNeverCostsTheTurn() = runTest {
        val whole = DotCallBrain(model) { throw IllegalStateException("store unreadable") }.reply(history) {}
        assertEquals("Here's my take.", whole)
    }

    @Test
    fun warmingUpWarmsTheModel() = runTest {
        DotCallBrain(model) { Turn.Pass }.warmUp()
        assertTrue(warmed == 1)
    }
}
