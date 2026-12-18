package app.geeg.call

import app.geeg.local.PhoneWarm
import app.geeg.providers.ChatMessage
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The phone's model reuses what it read only when the next prompt starts with exactly the same text.
 * What it reads between turns must therefore be the start of the next turn's prompt, to the letter.
 */
class PhoneCallBrainPromptTest {

    private val system = listOf("You are Geegee.\n\nKeep in mind (don't read this out):\ncfg likes short answers")
    private val soFar = listOf(
        ChatMessage(ChatMessage.Role.USER, "hi"),
        ChatMessage(ChatMessage.Role.ASSISTANT, "Hey, what's up?"),
    )

    @Test
    fun whatIsReadAheadIsTheStartOfTheNextTurnsPrompt() {
        val ahead = PhoneCallBrain.ahead(system, soFar, maxTurns = 18)
        val next = PhoneCallBrain.prompt(system, soFar + ChatMessage(ChatMessage.Role.USER, "what's the weather like"), maxTurns = 18)

        assertEquals(next.dropLast(1), ahead.dropLast(1))
        // A stand-in for cfg's next line, so everything in front of it is read.
        assertEquals("user" to PhoneWarm.NEXT, ahead.last())
    }

    @Test
    fun aCallThatHasJustBegunReadsItsSystemMessage() {
        assertEquals(listOf("system" to system.single(), "user" to PhoneWarm.NEXT), PhoneCallBrain.ahead(system, emptyList(), maxTurns = 18))
    }
}
