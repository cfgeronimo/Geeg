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
    fun theModelGetsTheLinesTheWindowPicksAndTheConductorStillSeesThemAll() = runTest {
        var modelSaw: List<ChatMessage>? = null
        var conductorSaw: List<ChatMessage>? = null
        val model = CallBrain { history, _ -> modelSaw = history; "ok" }
        val long = (0..12).map { ChatMessage(if (it % 2 == 0) ChatMessage.Role.USER else ChatMessage.Role.ASSISTANT, "line $it") }

        DotCallBrain(model, window = { it.takeLast(3) }) { conductorSaw = it; Turn.Pass }.reply(long) {}

        assertEquals(long, conductorSaw)
        assertEquals(long.takeLast(3), modelSaw)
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

    private class Reader : CallBrain {
        var read: List<ChatMessage>? = null
        override suspend fun reply(history: List<ChatMessage>, onText: (String) -> Unit) = ""
        override suspend fun readAhead(history: List<ChatMessage>) {
            read = history
        }
    }

    @Test
    fun betweenTurnsTheModelReadsTheCallAsTheNextTurnWillSeeIt() = runTest {
        // N30, Dec 18: each answer began with 3 to 5 s of reading the last exchange. Read while cfg thinks.
        val model = Reader()
        var windowSaw: List<ChatMessage>? = null
        val soFar = (0..5).map { ChatMessage(if (it % 2 == 0) ChatMessage.Role.USER else ChatMessage.Role.ASSISTANT, "line $it") }

        DotCallBrain(model, window = { windowSaw = it; it.takeLast(3) }, readsAhead = { true }) { Turn.Pass }.readAhead(soFar)

        // The window is asked as on the next turn, with one more line of cfg's; the model reads what is in front of it.
        assertEquals(soFar, windowSaw!!.dropLast(1))
        assertEquals(ChatMessage.Role.USER, windowSaw!!.last().role)
        assertEquals(soFar.takeLast(2), model.read)
    }

    @Test
    fun nothingIsReadAheadUnlessItIsSwitchedOn() = runTest {
        val model = Reader()
        DotCallBrain(model) { Turn.Pass }.readAhead(history)
        assertEquals(null, model.read)
    }

    @Test
    fun warmingUpWarmsTheModel() = runTest {
        DotCallBrain(model) { Turn.Pass }.warmUp()
        assertTrue(warmed == 1)
    }
}
