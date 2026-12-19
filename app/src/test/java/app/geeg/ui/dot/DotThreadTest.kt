package app.geeg.ui.dot

import app.geeg.call.CallPhase
import app.geeg.call.CallState
import app.geeg.call.CallUiState
import app.geeg.conversation.Channel
import app.geeg.conversation.Line
import app.geeg.dot.DotJob
import app.geeg.providers.ChatMessage
import app.geeg.providers.ChatMessage.Role
import app.geeg.ui.chat.ChatItem
import app.geeg.ui.chat.ChatUiState
import app.geeg.ui.dot.DotThread.Row
import java.time.ZoneId
import java.time.ZonedDateTime
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** What the conductor's screen shows: the one thread, what is happening now, and the avatar's mood. */
class DotThreadTest {

    private val zone = ZoneId.of("America/Los_Angeles")
    private fun at(day: Int, hour: Int, minute: Int) = ZonedDateTime.of(2026, 12, day, hour, minute, 0, 0, zone).toInstant().toEpochMilli()
    private val now = at(18, 9, 0)

    private var id = 0L
    private fun mine(text: String, at: Long, via: Channel = Channel.CHAT) = Line(++id, 1, ChatMessage(Role.USER, text), via, at)
    private fun theirs(text: String, at: Long, via: Channel = Channel.CHAT) = Line(++id, 1, ChatMessage(Role.ASSISTANT, text), via, at)

    private fun rows(
        lines: List<Line>,
        jobs: List<DotJob> = emptyList(),
        chat: ChatUiState = ChatUiState(),
        call: CallUiState = CallUiState(),
    ) = DotThread.rows(lines, jobs, chat, call, zone, now)

    @Test
    fun aQuietThreadIsATimeThenTheLinesWithSeenUnderTheLastAnsweredOne() {
        val got = rows(listOf(mine("hi", at(18, 8, 30)), theirs("Hey los.", at(18, 8, 30)), mine("what's 2 plus 2", at(18, 8, 31)), theirs("Four.", at(18, 8, 31))))
        assertEquals(
            listOf(
                Row.Time("Today 8:30 AM"),
                Row.Mine(1, "hi", seen = false),
                Row.Theirs(2, "Hey los.", job = null),
                Row.Mine(3, "what's 2 plus 2", seen = true),
                Row.Theirs(4, "Four.", job = null),
            ),
            got,
        )
    }

    @Test
    fun aLongGapOrANewDayGetsItsOwnTime() {
        val got = rows(
            listOf(
                theirs("old", at(10, 21, 5)),
                theirs("yesterday", at(17, 9, 41)),
                theirs("morning", at(18, 6, 0)),
                theirs("still morning", at(18, 6, 20)),
                theirs("later", at(18, 8, 0)),
            ),
        )
        assertEquals(
            listOf("Dec 10, 9:05 PM", "Yesterday 9:41 AM", "Today 6:00 AM", "Today 8:00 AM"),
            got.filterIsInstance<Row.Time>().map { it.label },
        )
        assertEquals("Tue 9:05 PM", DotThread.timeLabel(at(15, 21, 5), now, zone))
    }

    @Test
    fun aLineThatLinksToAJobCarriesItAndLosesTheLink() {
        val job = DotJob("t12", "research the best e-bikes", DotJob.State.DONE, text = "The Aventon Level 2.", startedAt = at(18, 8, 0))
        val got = rows(
            listOf(theirs("Done: research the best e-bikes. The Aventon Level 2.\n[Open the result](geeg://job/t12)", at(18, 8, 5), Channel.TASK)),
            jobs = listOf(job),
        )
        assertEquals(Row.Theirs(1, "Done: research the best e-bikes. The Aventon Level 2.", job), got.last())
    }

    @Test
    fun aJobDoneOnThePhoneCarriesItsResultUnderItsLineToo() {
        // cfg, Dec 18: "so things don't get cut off". A phone job's line said "The rest is on screen" and showed only a button.
        val job = DotJob("p1797637849123", "find me the best budget phone under 200 dollars", DotJob.State.DONE, text = "The Moto G (2026), and why.", startedAt = at(18, 8, 0))
        val got = rows(
            listOf(theirs("Done: find me the best budget phone under 200 dollars. The Moto G. The rest is on screen.\n[Open the result](geeg://job/p1797637849123)", at(18, 8, 5), Channel.TASK)),
            jobs = listOf(job),
        )
        assertEquals(Row.Theirs(1, "Done: find me the best budget phone under 200 dollars. The Moto G. The rest is on screen.", job), got.last())
        // Every id the conductor gives a phone job is taken: "p" and the clock.
        val id = "p" + System.currentTimeMillis()
        assertEquals(id, DotThread.jobLink("x\n[Open the result](geeg://job/$id)").second)
    }

    @Test
    fun aLinkToAJobThePhoneNoLongerKeepsIsJustTheLine() {
        val got = rows(listOf(theirs("Done: an old one.\n[Open the result](geeg://job/t3)", at(18, 8, 5), Channel.TASK)))
        assertEquals(Row.Theirs(1, "Done: an old one.", null), got.last())
    }

    @Test
    fun whileATypedAnswerIsOnItsWayTheThreadShowsTheStepThenTheWords() {
        val lines = listOf(mine("plan my day", at(18, 8, 59)))
        assertEquals(Row.Working("Checking memory and projects"), rows(lines, chat = ChatUiState(sending = true, step = "Checking memory and projects")).last())
        assertEquals(Row.Saying("First, coffee."), rows(lines, chat = ChatUiState(sending = true, streaming = "First, coffee.", step = "Writing")).last())
        // The message counts as seen once Geegee is on it.
        assertTrue((rows(lines, chat = ChatUiState(sending = true))[1] as Row.Mine).seen)
    }

    @Test
    fun aTypedMessageThatGotNoAnswerShowsTheTrouble() {
        val chat = ChatUiState(items = listOf(ChatItem.User(0, "hi"), ChatItem.Problem(1, ChatItem.Problem.Kind.ALL_FAILED)))
        assertEquals(Row.Trouble(ChatItem.Problem.Kind.ALL_FAILED), rows(listOf(mine("hi", at(18, 8, 59))), chat = chat).last())
        // Once something answered after it (a call, a result that came back), the trouble is history.
        val answered = listOf(mine("hi", at(18, 8, 59)), theirs("Done: the report.", at(18, 9, 0), Channel.TASK))
        assertEquals(Row.Theirs(3, "Done: the report.", null), rows(answered, chat = chat).last())
    }

    @Test
    fun inACallCfgsWordsShowAsTheyComeAndGeegeesAsTheyAreSpoken() {
        val lines = listOf(mine("hi", at(18, 8, 58), Channel.CALL), theirs("Hey los.", at(18, 8, 58), Channel.CALL))
        fun call(phase: CallPhase, heard: String = "", said: String = "", step: String = "") =
            CallUiState(active = true, call = CallState(phase = phase, heard = heard, said = said, step = step))

        assertEquals(Row.Hearing("what's the weath"), rows(lines, call = call(CallPhase.LISTENING, heard = "what's the weath")).last())
        // Thinking: cfg's finished words stay up (the call saves them once Geegee starts to answer), then the dots.
        assertEquals(
            listOf(Row.Hearing("what's the weather"), Row.Working("Checking the weather")),
            rows(lines, call = call(CallPhase.THINKING, heard = "what's the weather", step = "Checking the weather")).takeLast(2),
        )
        assertEquals(Row.Saying("Sunny and"), rows(lines, call = call(CallPhase.SPEAKING, heard = "what's the weather", said = "Sunny and")).last())
    }

    @Test
    fun whatTheCallAlreadySavedIsNotShownTwice() {
        val lines = listOf(mine("what's the weather", at(18, 8, 58), Channel.CALL), theirs("Sunny and warm.", at(18, 8, 58), Channel.CALL))
        val call = CallUiState(active = true, call = CallState(CallPhase.LISTENING, heard = "what's the weather", said = "Sunny and warm."))
        assertEquals(Row.Theirs(2, "Sunny and warm.", null), rows(lines, call = call).last())
        // News is saved before it is spoken, with its link; the spoken words are the same line.
        val news = lines + theirs("Done: the report.\n[Open the result](geeg://job/t12)", at(18, 8, 59), Channel.CALL)
        val speaking = CallUiState(active = true, call = CallState(CallPhase.SPEAKING, said = "Done: the report."))
        assertEquals(Row.Theirs(3, "Done: the report.", null), rows(news, call = speaking).last())
    }

    @Test
    fun theAvatarsMoodFollowsTheCallThenTheTypedAnswerThenTheLaptop() {
        fun call(phase: CallPhase, said: String = "", paused: Boolean = false) = CallUiState(active = true, call = CallState(phase = phase, said = said, paused = paused))
        val working = DotJob("t1", "research the best e-bikes", DotJob.State.WORKING, startedAt = now)
        val waiting = DotJob("t2", "email my brother", DotJob.State.WAITING_FOR_YES, startedAt = now)

        assertEquals(DotThread.Mood.LISTENING, DotThread.mood(call(CallPhase.LISTENING), ChatUiState(), listOf(working)))
        assertEquals(DotThread.Mood.THINKING, DotThread.mood(call(CallPhase.THINKING), ChatUiState(), emptyList()))
        assertEquals(DotThread.Mood.THINKING, DotThread.mood(call(CallPhase.SPEAKING), ChatUiState(), emptyList()))
        assertEquals(DotThread.Mood.SPEAKING, DotThread.mood(call(CallPhase.SPEAKING, said = "Sunny"), ChatUiState(), emptyList()))
        assertEquals(DotThread.Mood.IDLE, DotThread.mood(call(CallPhase.LISTENING, paused = true), ChatUiState(), emptyList()))
        assertEquals(DotThread.Mood.TROUBLE, DotThread.mood(CallUiState(problem = "The call could not start"), ChatUiState(), emptyList()))
        assertEquals(DotThread.Mood.THINKING, DotThread.mood(CallUiState(), ChatUiState(sending = true), listOf(working)))
        assertEquals(DotThread.Mood.ASKING, DotThread.mood(CallUiState(), ChatUiState(), listOf(working, waiting)))
        assertEquals(DotThread.Mood.WORKING, DotThread.mood(CallUiState(), ChatUiState(), listOf(working)))
        assertEquals(DotThread.Mood.IDLE, DotThread.mood(CallUiState(), ChatUiState(), emptyList()))
    }

    @Test
    fun theLineUnderTheNameSaysWhatGeegeeIsDoing() {
        fun call(phase: CallPhase, said: String = "", step: String = "", paused: Boolean = false) =
            CallUiState(active = true, call = CallState(phase = phase, said = said, step = step, paused = paused))
        val one = DotJob("t1", "research the best e-bikes", DotJob.State.WORKING, startedAt = now)
        val two = DotJob("t2", "plan my Saturday", DotJob.State.WORKING, startedAt = now)
        val waiting = DotJob("t3", "email my brother", DotJob.State.WAITING_FOR_YES, startedAt = now)

        assertEquals("Listening", DotThread.status(call(CallPhase.LISTENING), ChatUiState(), listOf(one)))
        assertEquals("Thinking…", DotThread.status(call(CallPhase.THINKING), ChatUiState(), emptyList()))
        assertEquals("Checking the weather", DotThread.status(call(CallPhase.THINKING, step = "Checking the weather"), ChatUiState(), emptyList()))
        assertEquals("Speaking", DotThread.status(call(CallPhase.SPEAKING, said = "Sunny"), ChatUiState(), emptyList()))
        assertEquals("Muted · Tap the mic to carry on", DotThread.status(call(CallPhase.LISTENING, paused = true), ChatUiState(), emptyList()))
        assertEquals("Thinking…", DotThread.status(CallUiState(), ChatUiState(sending = true), emptyList()))
        assertEquals("Needs your yes", DotThread.status(CallUiState(), ChatUiState(), listOf(one, waiting)))
        assertEquals("Research the best e-bikes", DotThread.status(CallUiState(), ChatUiState(), listOf(one)))
        assertEquals("Working on 2 things", DotThread.status(CallUiState(), ChatUiState(), listOf(one, two)))
        assertEquals("Active", DotThread.status(CallUiState(), ChatUiState(), emptyList()))
    }

    @Test
    fun whileACallIsGettingReadyTheScreenSaysSo() {
        // Opening the voice takes several seconds on the N30 (the voice and the hearing load): not "Active", not silence.
        val starting = CallUiState(starting = true)
        assertEquals("Getting ready to listen…", DotThread.status(starting, ChatUiState(), emptyList()))
        assertEquals(DotThread.Mood.THINKING, DotThread.mood(starting, ChatUiState(), emptyList()))
    }

    @Test
    fun aCallsLengthIsShownAsMinutesAndSeconds() {
        assertEquals("00:07", DotThread.clock(7_400))
        assertEquals("02:34", DotThread.clock(154_000))
        assertEquals("61:05", DotThread.clock(3_665_000))
    }
}
