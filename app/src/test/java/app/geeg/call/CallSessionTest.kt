package app.geeg.call

import app.geeg.commands.CommandName
import app.geeg.commands.CommandResult
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.flow.MutableSharedFlow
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
    fun aMicrophoneThatCannotStartIsSaidOutLoudInsteadOfASilentCall() = runTest {
        val call = CallSession(
            ears = { kotlinx.coroutines.flow.flow { throw IllegalStateException("startRecording() called on an uninitialized AudioRecord") } },
            mouth = mouth, commands = { CommandResult.Done("") }, scope = backgroundScope,
            brain = { _, _ -> "" }, greeting = "Yo, what's going on?",
        )
        val job = call.start()
        runCurrent()
        assertEquals(listOf("Yo, what's going on?", CallSession.MIC_PROBLEM), said)
        assertEquals(CallSession.MIC_PROBLEM, call.state.value.said)
        assertTrue(job.isCompleted)
    }

    /** Answers every turn with one sentence and notes each reading ahead; [hold] keeps a reading going until it is stopped. */
    private class ReadingBrain(private val hold: Boolean = false, private val fail: Boolean = false) : CallBrain {
        val read = mutableListOf<List<ChatMessage>>()
        var stopped = 0

        override suspend fun reply(history: List<ChatMessage>, onText: (String) -> Unit): String {
            onText("It is noon.")
            return "It is noon."
        }

        override suspend fun readAhead(history: List<ChatMessage>) {
            read += history
            if (fail) throw IllegalStateException("The conversation is too long for the on-phone model")
            if (hold) try { awaitCancellation() } finally { stopped++ }
        }
    }

    @Test
    fun onceAnAnswerIsSpokenTheBrainReadsTheCallSoFarForTheNextOne() = runTest {
        val brain = ReadingBrain()
        val call = session(backgroundScope, brain)
        call.start()
        runCurrent()
        heard.emit(Heard.Final("what time is it"))
        runCurrent()

        assertEquals(
            listOf(
                listOf(
                    ChatMessage(ChatMessage.Role.USER, "what time is it"),
                    ChatMessage(ChatMessage.Role.ASSISTANT, "It is noon."),
                ),
            ),
            brain.read,
        )
    }

    @Test
    fun cfgTalkingAgainStopsTheReadingAhead() = runTest {
        val brain = ReadingBrain(hold = true)
        val call = session(backgroundScope, brain)
        call.start()
        runCurrent()
        heard.emit(Heard.Final("what time is it"))
        runCurrent()
        assertEquals(1, brain.read.size)
        assertEquals(0, brain.stopped)

        heard.emit(Heard.Final("and in tokyo"))
        runCurrent()

        // The first reading gave way to the new turn; after its answer the call is read again.
        assertEquals(1, brain.stopped)
        assertEquals(2, brain.read.size)
        assertEquals(4, brain.read.last().size)
    }

    @Test
    fun aReadingAheadThatFailsNeverCostsTheCall() = runTest {
        val brain = ReadingBrain(fail = true)
        val call = session(backgroundScope, brain)
        call.start()
        runCurrent()
        heard.emit(Heard.Final("what time is it"))
        runCurrent()
        heard.emit(Heard.Final("and in tokyo"))
        runCurrent()

        assertEquals(listOf("It is noon.", "It is noon."), said)
        assertEquals(CallPhase.LISTENING, call.state.value.phase)
    }

    @Test
    fun afterTheGreetingTheBrainReadsTheLinesTheCallStartsWith() = runTest {
        val brain = ReadingBrain()
        val earlier = listOf(
            ChatMessage(ChatMessage.Role.USER, "remind me what we said about the trip"),
            ChatMessage(ChatMessage.Role.ASSISTANT, "You wanted to leave on Friday."),
        )
        val call = CallSession(
            ears = { heard }, mouth = mouth, commands = { CommandResult.Done("") }, scope = backgroundScope,
            brain = brain, seed = earlier, greeting = "Hey.",
        )
        call.start()
        runCurrent()

        assertEquals(listOf(earlier), brain.read)
    }

    @Test
    fun answersSentenceBySentenceAndRemembersTheTurn() = runTest {
        val call = session(backgroundScope) { _, onText ->
            listOf("Paris is the ", "capital. It is in ", "France.").forEach(onText)
            "Paris is the capital. It is in France."
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("what is the capital of france"))
        runCurrent()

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
        runCurrent()

        assertEquals(listOf(CommandName.SPOTIFY_PLAY), ran)
        assertEquals(listOf("Playing “Hey Jude” on Spotify."), said)
    }

    @Test
    fun newsFromOutsideIsSaidWhenGeegIsFreeAndKeptAsItsOwnLine() = runTest {
        val saved = mutableListOf<ChatMessage>()
        val call = CallSession(
            ears = { heard }, mouth = mouth, commands = { CommandResult.Done("") }, scope = backgroundScope,
            onRemember = { saved += it }, brain = { _, _ -> "" },
        )
        call.start()
        runCurrent()
        call.announce("Done: research the best e-bikes.")
        runCurrent()

        assertEquals(listOf("Done: research the best e-bikes."), said)
        assertEquals(CallPhase.LISTENING, call.state.value.phase)
        assertEquals(listOf(ChatMessage(ChatMessage.Role.ASSISTANT, "Done: research the best e-bikes.")), call.history)
        assertEquals(call.history, saved)
        assertEquals(listOf("Done: research the best e-bikes."), call.state.value.lines.map { it.text })
    }

    @Test
    fun newsCanBeKeptWithMoreThanIsSaid() = runTest {
        val call = session(backgroundScope) { _, _ -> "" }
        call.start()
        runCurrent()
        call.announce("Done: the report.", kept = "Done: the report.\n[Open the result](geeg://job/t12)")
        runCurrent()

        assertEquals(listOf("Done: the report."), said)
        assertEquals("Done: the report.", call.state.value.said)
        assertEquals("Done: the report.\n[Open the result](geeg://job/t12)", call.history.single().text)
    }

    @Test
    fun newsWaitsUntilTheAnswerInProgressIsFinished() = runTest {
        holdSecondSentence = CompletableDeferred()
        val call = session(backgroundScope) { _, onText ->
            onText("First part. Second part. ")
            "First part. Second part."
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("tell me something"))
        runCurrent()
        call.announce("Done: the report.")
        runCurrent()
        assertEquals(listOf("First part.", "Second part."), said)

        holdSecondSentence!!.complete(Unit)
        runCurrent()
        assertEquals(listOf("First part.", "Second part.", "Done: the report."), said)
        assertEquals("Done: the report.", call.history.last().text)
    }

    @Test
    fun newsIsHeldWhileTheCallIsPausedAndSaidAfterResume() = runTest {
        val call = session(backgroundScope) { _, _ -> "" }
        call.start()
        runCurrent()
        call.pause()
        call.announce("Done: the report.")
        runCurrent()
        assertTrue(said.isEmpty())

        call.resume()
        runCurrent()
        assertEquals(listOf("Done: the report."), said)
    }

    @Test
    fun talkingOverNewsStopsItAndStartsCfgsTurn() = runTest {
        var asked = ""
        val gate = CompletableDeferred<Unit>()
        val slowMouth = object : Mouth {
            override suspend fun say(text: String) {
                said += text
                if (text.startsWith("Done:")) gate.await()
            }

            override fun stop() {
                stops++
            }
        }
        val call = CallSession(
            ears = { heard }, mouth = slowMouth, commands = { CommandResult.Done("") }, scope = backgroundScope,
            brain = { history, onText ->
                asked = history.last().text
                onText("Sure thing. ")
                "Sure thing."
            },
        )
        call.start()
        runCurrent()
        call.announce("Done: the report is ready for you.")
        runCurrent()
        assertEquals(CallPhase.SPEAKING, call.state.value.phase)

        heard.emit(Heard.Final("hold on what time is it"))
        runCurrent()

        assertEquals(1, stops)
        assertEquals("hold on what time is it", asked)
        assertEquals(listOf("Done: the report is ready for you.", "Sure thing."), said)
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

        // Voice activity alone (a cough, the room) is not enough; cfg's own words are.
        heard.emit(Heard.SpeechStarted)
        runCurrent()
        assertEquals(0, stops)
        heard.emit(Heard.Partial("wait stop"))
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
        runCurrent()

        assertEquals(2, calls)
        assertEquals(listOf("Sure."), said.take(1))
    }

    @Test
    fun theSecondHalfOfASentenceWhileThinkingJoinsTheFirst() = runTest {
        val saved = mutableListOf<ChatMessage>()
        val asked = mutableListOf<String>()
        var calls = 0
        val call = CallSession(
            ears = { heard }, mouth = mouth, commands = { CommandResult.Done("") }, scope = backgroundScope,
            onRemember = { saved += it }, now = { 1_000L },
            brain = { history, onText ->
                asked += history.last().text
                if (++calls == 1) awaitCancellation()
                onText("On it. ")
                "On it."
            },
        )
        call.start()
        runCurrent()
        heard.emit(Heard.Final("Find out."))
        runCurrent()
        heard.emit(Heard.Final("today's Pokémon GO events."))
        runCurrent()

        assertEquals(listOf("Find out.", "Find out today's Pokémon GO events."), asked)
        assertEquals(
            listOf(ChatMessage(ChatMessage.Role.USER, "Find out today's Pokémon GO events."), ChatMessage(ChatMessage.Role.ASSISTANT, "On it.")),
            saved,
        )
        assertEquals(listOf("Find out today's Pokémon GO events.", "On it."), call.state.value.lines.map { it.text })
    }

    @Test
    fun aLateSecondSentenceIsANewTurn() = runTest {
        var clock = 1_000L
        val asked = mutableListOf<String>()
        var calls = 0
        val call = CallSession(
            ears = { heard }, mouth = mouth, commands = { CommandResult.Done("") }, scope = backgroundScope,
            now = { clock },
            brain = { history, onText ->
                asked += history.last().text
                if (++calls == 1) awaitCancellation()
                onText("Okay. ")
                "Okay."
            },
        )
        call.start()
        runCurrent()
        heard.emit(Heard.Final("first thing"))
        runCurrent()
        clock += 5_000
        heard.emit(Heard.Final("something else"))
        runCurrent()

        assertEquals(listOf("first thing", "something else"), asked)
    }

    @Test
    fun pauseStopsGeegAndIgnoresTheMicUntilResume() = runTest {
        holdSecondSentence = CompletableDeferred()
        var calls = 0
        val call = session(backgroundScope) { _, onText ->
            calls++
            onText("First part. Second part. ")
            awaitCancellation()
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("tell me a story"))
        runCurrent()

        call.pause()
        runCurrent()
        assertEquals(1, stops)
        assertTrue(call.state.value.paused)
        heard.emit(Heard.Final("are you there"))
        runCurrent()
        assertEquals(1, calls)

        call.resume()
        heard.emit(Heard.Final("are you there"))
        runCurrent()
        assertEquals(2, calls)
    }

    @Test
    fun tryAgainAsksTheSameThingAfterAFailure() = runTest {
        var calls = 0
        val call = session(backgroundScope) { history, onText ->
            if (++calls == 1) error("model broke")
            onText("It's sunny. ")
            "It's sunny. ${history.size}"
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("what's the weather"))
        runCurrent()
        assertTrue(call.state.value.canRetry)

        call.retry()
        runCurrent()

        assertEquals(2, calls)
        assertEquals(false, call.state.value.canRetry)
        assertEquals(
            listOf(ChatMessage(ChatMessage.Role.USER, "what's the weather"), ChatMessage(ChatMessage.Role.ASSISTANT, "It's sunny.")),
            call.history,
        )
    }

    @Test
    fun theStepGeegReportsIsShownWhileItThinks() = runTest {
        val release = CompletableDeferred<Unit>()
        val call = session(backgroundScope) { _, onText ->
            app.geeg.providers.step("Checking the weather")
            release.await()
            onText("Sunny. ")
            "Sunny."
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("what's the weather"))
        runCurrent()
        assertEquals(CallPhase.THINKING, call.state.value.phase)
        assertEquals("Checking the weather", call.state.value.step)
        release.complete(Unit)
        runCurrent()
        assertEquals(listOf("Sunny."), said)
    }

    @Test
    fun noiseWhileThinkingDoesNotCancelTheAnswer() = runTest {
        val thinking = CompletableDeferred<Unit>()
        val call = session(backgroundScope) { _, onText ->
            thinking.await()
            onText("Here it is. ")
            "Here it is."
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("what time is it"))
        runCurrent()
        assertEquals(CallPhase.THINKING, call.state.value.phase)

        heard.emit(Heard.SpeechStarted)
        heard.emit(Heard.Partial("uh"))
        runCurrent()
        thinking.complete(Unit)
        runCurrent()

        assertEquals(0, stops)
        assertEquals(listOf("Here it is."), said)
    }

    @Test
    fun geegHearingItsOwnVoiceDoesNotInterruptItself() = runTest {
        holdSecondSentence = CompletableDeferred()
        val call = session(backgroundScope) { _, onText ->
            onText("The weather is sunny today. It will be warm later. ")
            awaitCancellation()
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("how is the weather"))
        runCurrent()
        assertEquals(CallPhase.SPEAKING, call.state.value.phase)

        heard.emit(Heard.Partial("the weather is sunny"))
        heard.emit(Heard.Final("the weather is sunny today"))
        runCurrent()

        assertEquals(0, stops)
        assertEquals(CallPhase.SPEAKING, call.state.value.phase)
        assertEquals(1, call.history.count { it.role == ChatMessage.Role.USER })
    }

    @Test
    fun aFailingModelSaysSoAndKeepsListening() = runTest {
        var calls = 0
        val call = session(backgroundScope) { _, onText ->
            calls++
            if (calls == 1) throw RuntimeException("boom")
            onText("Fine now. ")
            "Fine now."
        }
        call.start()
        runCurrent()
        heard.emit(Heard.Final("hello"))
        runCurrent()
        assertEquals(listOf("Sorry, something went wrong on my side."), said)
        assertEquals(CallPhase.LISTENING, call.state.value.phase)

        heard.emit(Heard.Final("hello again"))
        runCurrent()
        assertEquals("Fine now.", said.last())
    }

    @Test
    fun greetsWhenTheCallOpens() = runTest {
        val call = CallSession(
            ears = { heard }, mouth = mouth, brain = { _, _ -> "" }, commands = { CommandResult.Done("") },
            scope = backgroundScope, greeting = "Hey los.",
        )
        call.start()
        runCurrent()
        assertEquals(listOf("Hey los."), said)
        assertEquals(CallPhase.LISTENING, call.state.value.phase)
        assertTrue(call.history.isEmpty())
        // The greeting stays on screen as the first transcript line after the first turn.
        assertEquals(listOf("Hey los."), call.state.value.lines.map { it.text })
    }

    @Test
    fun aSlowAnswerGetsAFillerThatIsNotRemembered() = runTest {
        val ready = CompletableDeferred<Unit>()
        val call = CallSession(
            ears = { heard }, mouth = mouth, commands = { CommandResult.Done("") }, scope = backgroundScope,
            brain = { _, onText ->
                ready.await()
                onText("It's sunny. ")
                "It's sunny."
            },
            fillerAfterMillis = 1_000,
        )
        call.start()
        runCurrent()
        heard.emit(Heard.Final("how's the weather"))
        runCurrent()
        assertTrue(said.isEmpty())
        testScheduler.advanceTimeBy(1_100)
        runCurrent()
        assertEquals(1, said.size)
        ready.complete(Unit)
        runCurrent()
        assertEquals("It's sunny.", said.last())
        assertEquals(ChatMessage(ChatMessage.Role.ASSISTANT, "It's sunny."), call.history.last())
    }

    @Test
    fun aFastAnswerHasNoFiller() = runTest {
        val call = CallSession(
            ears = { heard }, mouth = mouth, commands = { CommandResult.Done("") }, scope = backgroundScope,
            brain = { _, onText -> onText("Sure. "); "Sure." },
            fillerAfterMillis = 1_000,
        )
        call.start()
        runCurrent()
        heard.emit(Heard.Final("can you hear me"))
        runCurrent()
        testScheduler.advanceTimeBy(5_000)
        runCurrent()
        assertEquals(listOf("Sure."), said)
    }

    @Test
    fun byeHangsUp() = runTest {
        var hungUp = false
        var asked = false
        val call = CallSession(
            ears = { heard }, mouth = mouth, commands = { CommandResult.Done("") }, scope = backgroundScope,
            brain = { _, _ -> asked = true; "" },
            onHangUp = { hungUp = true },
        )
        call.start()
        runCurrent()
        heard.emit(Heard.Final("Okay, bye Geeg."))
        runCurrent()
        assertTrue(hungUp)
        assertTrue(!asked)
        assertEquals(listOf("Okay, talk soon."), said)
    }
}
