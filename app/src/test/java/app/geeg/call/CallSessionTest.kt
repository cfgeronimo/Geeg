package app.geeg.call

import app.geeg.commands.CommandName
import app.geeg.commands.CommandResult
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class CallSessionTest {

    private val heard = MutableSharedFlow<Heard>(extraBufferCapacity = 16)
    private val said = mutableListOf<String>()
    private var stops = 0
    private var holdSecondSentence: CompletableDeferred<Unit>? = null
    private val ran = mutableListOf<CommandName>()

    private val mouth = object : Mouth {
        override suspend fun say(text: String) {
            said += text
            if (said.size == 2) holdSecondSentence?.await()
        }

        override fun stop() {
            stops++
        }
    }

    private fun session(scope: kotlinx.coroutines.CoroutineScope, brain: CallBrain) = CallSession(
        ears = { heard },
        mouth = mouth,
        brain = brain,
        commands = { command ->
            ran += command.name
            CommandResult.Done(command.doneMessage())
        },
        scope = scope,
    )

    @Test
    fun answersSentenceBySentenceAndRemembersTheTurn() = runTest {
        val call = session(backgroundScope) { _, onText ->
            listOf("Paris is the ", "capital. It is in ", "France.").forEach(onText)
            "Paris is the capital. It is in France."
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("what is the capital of france"))
        advanceUntilIdle()

        assertEquals(listOf("Paris is the capital.", "It is in France."), said)
        assertEquals(CallPhase.LISTENING, call.state.value.phase)
        assertEquals(
            listOf(
                ChatMessage(ChatMessage.Role.USER, "what is the capital of france"),
                ChatMessage(ChatMessage.Role.ASSISTANT, "Paris is the capital. It is in France."),
            ),
            call.history,
        )
    }

    @Test
    fun aCommandRunsAndIsNeverReadOut() = runTest {
        val call = session(backgroundScope) { _, onText ->
            listOf("CMD spo", "tify.play Hey Jude").forEach(onText)
            "CMD spotify.play Hey Jude"
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("play hey jude"))
        advanceUntilIdle()

        assertEquals(listOf(CommandName.SPOTIFY_PLAY), ran)
        assertEquals(listOf("Playing “Hey Jude” on Spotify."), said)
    }

    @Test
    fun talkingOverGeegStopsItAtOnce() = runTest {
        holdSecondSentence = CompletableDeferred()
        val call = session(backgroundScope) { _, onText ->
            onText("First part. Second part. ")
            awaitCancellation()
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("tell me a story"))
        runCurrent()
        assertEquals(CallPhase.SPEAKING, call.state.value.phase)

        heard.emit(Heard.SpeechStarted)
        runCurrent()

        assertEquals(1, stops)
        assertEquals(CallPhase.LISTENING, call.state.value.phase)
        assertEquals(listOf("First part.", "Second part."), said)
        assertTrue(call.history.last() == ChatMessage(ChatMessage.Role.ASSISTANT, "First part."))
    }

    @Test
    fun aNewTurnWhileThinkingReplacesTheOldOne() = runTest {
        var calls = 0
        val call = session(backgroundScope) { history, onText ->
            calls++
            if (calls == 1) awaitCancellation()
            onText("Sure. ")
            "Sure. ${history.last().text}"
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("first"))
        runCurrent()
        heard.emit(Heard.Final("second"))
        advanceUntilIdle()

        assertEquals(2, calls)
        assertEquals(listOf("Sure."), said.take(1))
    }
}
