package app.geeg.ui.dot

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import app.geeg.dot.DotJob
import app.geeg.ui.dot.DotThread.Row
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** The conductor's screen from the outside: what is on it and what its buttons do. */
@RunWith(RobolectricTestRunner::class)
class DotScreenTest {

    @get:Rule
    val compose = createComposeRule()

    private val accent = DotColors.accent(0)
    private val done = DotJob("t12", "research the best e-bikes", DotJob.State.DONE, text = "The Aventon Level 2 is the pick.", startedAt = 0)

    @Test
    fun theThreadShowsBothSidesTheTimeAndWhatGeegeeIsDoing() {
        compose.setContent {
            DotTheme(accent) {
                DotScreen(
                    rows = listOf(Row.Time("Today 8:30 AM"), Row.Mine(1, "what's 2 plus 2", seen = true), Row.Theirs(2, "Four.", null), Row.Working("Checking the weather")),
                    mood = DotThread.Mood.THINKING, status = "Thinking…", accent = accent, name = "Geegee",
                )
            }
        }
        listOf("Today 8:30 AM", "what's 2 plus 2", "Seen", "Four.", "Checking the weather", "Thinking…", "Geegee").forEach {
            assertTrue(it, compose.onAllNodesWithText(it).fetchSemanticsNodes().isNotEmpty())
        }
        compose.onNodeWithContentDescription("Geegee, thinking").assertIsDisplayed()
    }

    @Test
    fun aTypedMessageIsSentTrimmedAndTheBoxIsCleared() {
        val sent = mutableListOf<String>()
        compose.setContent {
            DotTheme(accent) { DotScreen(emptyList(), DotThread.Mood.IDLE, "Active", accent, "Geegee", onSend = { sent += it }) }
        }
        compose.onNodeWithText("Message Geegee").assertIsDisplayed()
        compose.onNode(hasSetTextAction()).performTextInput("  plan my Saturday ")
        compose.onNodeWithContentDescription("Send").performClick()

        assertEquals(listOf("plan my Saturday"), sent)
        compose.onNodeWithText("Message Geegee").assertIsDisplayed()
    }

    @Test
    fun thePhoneButtonAndTheMicStartACallAndTheNameOpensTheWork() {
        val did = mutableListOf<String>()
        compose.setContent {
            DotTheme(accent) {
                DotScreen(emptyList(), DotThread.Mood.IDLE, "Active", accent, "Geegee", onCall = { did += "call" }, onActivity = { did += "activity" }, onMenu = { did += "menu" })
            }
        }
        compose.onNodeWithContentDescription("Call Geegee").performClick()
        compose.onNodeWithContentDescription("Talk to Geegee").performClick()
        compose.onNodeWithText("Geegee").performClick()
        compose.onNodeWithContentDescription("Menu").performClick()
        assertEquals(listOf("call", "call", "activity", "menu"), did)
    }

    @Test
    fun inACallTheClockShowsAndTheButtonsMuteAndEndIt() {
        val did = mutableListOf<String>()
        compose.setContent {
            DotTheme(accent) {
                DotScreen(
                    rows = listOf(Row.Hearing("what's the weath")), mood = DotThread.Mood.LISTENING, status = "Listening", accent = accent, name = "Geegee",
                    inCall = true, callClock = "02:34", onEndCall = { did += "end" }, onMute = { did += "mute" },
                )
            }
        }
        compose.onNodeWithText("02:34").assertIsDisplayed()
        compose.onNodeWithText("what's the weath").assertIsDisplayed()
        compose.onNodeWithText("Mute").performClick()
        compose.onNodeWithText("End call").performClick()
        compose.onNodeWithContentDescription("End call").performClick()
        assertEquals(listOf("mute", "end", "end"), did)
    }

    @Test
    fun aQuestionThatWantsAYesHasAllowAndDeny() {
        val did = mutableListOf<String>()
        compose.setContent {
            DotTheme(accent) {
                DotScreen(
                    emptyList(), DotThread.Mood.ASKING, "Needs your yes", accent, "Geegee",
                    ask = DotAsk("Allow Geegee to do this?", "Email my brother the summary", "t12"),
                    onAllow = { did += "allow" }, onDeny = { did += "deny" },
                )
            }
        }
        compose.onNodeWithText("Allow Geegee to do this?").assertIsDisplayed()
        compose.onNodeWithText("Email my brother the summary").assertIsDisplayed()
        compose.onNodeWithText("Allow").performClick()
        compose.onNodeWithText("Deny").performClick()
        assertEquals(listOf("allow", "deny"), did)
    }

    @Test
    fun aResultSitsUnderItsLineWithThumbsAndCountsAsSeen() {
        val rated = mutableListOf<Pair<String, Boolean>>()
        val seen = mutableListOf<String>()
        val opened = mutableListOf<String>()
        compose.setContent {
            DotTheme(accent) {
                DotScreen(
                    rows = listOf(Row.Theirs(1, "Done: research the best e-bikes.", done)), mood = DotThread.Mood.IDLE, status = "Active", accent = accent, name = "Geegee",
                    onRate = { id, good -> rated += id to good }, onSeen = { seen += it }, onOpenJob = { opened += it },
                )
            }
        }
        compose.onNodeWithText("Research the best e-bikes").assertIsDisplayed()
        compose.onNodeWithText("The Aventon Level 2 is the pick.").assertIsDisplayed()
        compose.onNodeWithContentDescription("Good result").performClick()
        compose.onNodeWithText("Open").performClick()

        assertEquals(listOf("t12" to true), rated)
        assertEquals(listOf("t12"), seen)
        assertEquals(listOf("t12"), opened)
    }

    @Test
    fun theWorkListNamesEachJobAndOpensIt() {
        val opened = mutableListOf<String>()
        val working = DotJob("t13", "plan my Saturday in Portland", DotJob.State.WORKING, startedAt = 0)
        compose.setContent {
            DotTheme(accent) { DotActivityList(listOf(working, done), accent, DotThread.Mood.WORKING, "Geegee", now = 60_000, onBack = {}, onOpen = { opened += it }) }
        }
        compose.onNodeWithText("Plan my Saturday in Portland").assertIsDisplayed()
        compose.onNodeWithText("The Aventon Level 2 is the pick.").assertIsDisplayed()
        compose.onNodeWithText("Research the best e-bikes").performClick()
        assertEquals(listOf("t12"), opened)
    }

    @Test
    fun theMenuLeadsToTheRestAndHasTheVoiceAndHearingSwitches() {
        val did = mutableListOf<String>()
        compose.setContent {
            DotTheme(accent) {
                DotMenu(
                    accentIndex = 0, onBack = { did += "back" }, onActivity = { did += "activity" }, onMemory = { did += "memory" }, onProjects = null,
                    onSettings = { did += "settings" }, onNewConversation = { did += "new" }, onAccent = { did += "accent$it" },
                    kokoroAvailable = true, kokoro = true, onKokoro = { did += "kokoro=$it" }, soniqo = false, onSoniqo = { did += "soniqo=$it" },
                )
            }
        }
        compose.onNodeWithText("Projects").assertDoesNotExist()
        compose.onNodeWithText("Activity").performClick()
        compose.onNodeWithText("Memory").performClick()
        compose.onNodeWithText("Settings").performClick()
        compose.onNodeWithText("Nicer voice").performScrollTo().performClick()
        compose.onNodeWithText("Newer hearing").performScrollTo().performClick()
        assertEquals(listOf("activity", "memory", "settings", "kokoro=false", "soniqo=true"), did)
    }

    @Test
    fun onItsOwnTheEmptyWorkListSaysTheLaptopCanBeLinkedLater() {
        compose.setContent { DotTheme(accent) { DotActivityList(emptyList(), accent, DotThread.Mood.IDLE, "Geegee", now = 0, onBack = {}, onOpen = {}, laptop = false) } }
        assertTrue(compose.onAllNodesWithText("answers everything right on the phone", substring = true).fetchSemanticsNodes().isNotEmpty())
    }

    @Test
    fun anEmptyWorkListSaysWhatWillShowUpThere() {
        compose.setContent { DotTheme(accent) { DotActivityList(emptyList(), accent, DotThread.Mood.IDLE, "Geegee", now = 0, onBack = {}, onOpen = {}) } }
        assertTrue(compose.onAllNodesWithText("Nothing yet", substring = true).fetchSemanticsNodes().isNotEmpty())
    }

    @Test
    fun aJobShowsItsProgressItsResultAndWhatCanBeDone() {
        val did = mutableListOf<String>()
        val waiting = DotJob("t14", "email my brother the summary", DotJob.State.WAITING_FOR_YES, startedAt = 0)
        compose.setContent {
            DotTheme(accent) { DotActivityJob(waiting, now = 60_000, onBack = { did += "back" }, onAllow = { did += "allow" }, onDeny = { did += "deny" }) }
        }
        compose.onNodeWithText("Progress").assertIsDisplayed()
        compose.onNodeWithText("Waiting for your yes").assertIsDisplayed()
        compose.onNodeWithText("Allow").performScrollTo().performClick()
        compose.onNodeWithText("Deny").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Back").performClick()
        assertEquals(listOf("allow", "deny", "back"), did)
    }

    @Test
    fun aFinishedJobShowsTheWholeResultAndTakesAThumb() {
        val rated = mutableListOf<Boolean>()
        compose.setContent { DotTheme(accent) { DotActivityJob(done, now = 60_000, onBack = {}, onRate = { rated += it }) } }
        compose.onNodeWithText("Done").assertIsDisplayed()
        compose.onNodeWithText("The Aventon Level 2 is the pick.").assertIsDisplayed()
        compose.onNodeWithContentDescription("Bad result").performScrollTo().performClick()
        assertEquals(listOf(false), rated)
    }

    @Test
    fun aResultIsShownWholeInTheThread() {
        // cfg, Dec 18: "scale the chatbox for larger text boxes so things don't get cut off". It used to stop after eight lines.
        val usual = DotJob("p8", "compare two phones", DotJob.State.DONE, text = (1..20).joinToString("\n") { "Point $it of the answer." }, startedAt = 0)
        compose.setContent {
            DotTheme(accent) { DotScreen(rows = listOf(Row.Theirs(1, "Done: compare two phones.", usual)), mood = DotThread.Mood.IDLE, status = "Active", accent = accent, name = "Geegee") }
        }
        assertTrue(compose.onAllNodesWithText("Point 20 of the answer.", substring = true).fetchSemanticsNodes().isNotEmpty())
        compose.onNodeWithText("Show all of it").assertDoesNotExist()
    }

    @Test
    fun onlyAVeryLongResultIsCutAndTheRestIsOneTapAway() {
        val long = DotJob("p7", "list sixty things", DotJob.State.DONE, text = (1..60).joinToString("\n") { "Line number $it of the answer." }, startedAt = 0)
        compose.setContent {
            DotTheme(accent) { DotScreen(rows = listOf(Row.Theirs(1, "Done: list sixty things.", long)), mood = DotThread.Mood.IDLE, status = "Active", accent = accent, name = "Geegee") }
        }
        compose.onNodeWithText("Show all of it").performScrollTo().performClick()
        compose.onNodeWithText("Show less").assertExists()
        compose.onNodeWithText("Show all of it").assertDoesNotExist()
    }

    @Test
    fun aLongJobNameIsShownInFullUnderTheResultsLine() {
        val task = "find me the best budget phone for my phone swarm that unlocks and has enough memory"
        val job = DotJob("p9", task, DotJob.State.DONE, text = "The Moto G Power.", startedAt = 0)
        // Said aloud the name stays short; on screen it is not cut at 48 characters any more.
        assertEquals("Find me the best budget phone for my phone…", app.geeg.dot.Conductor.title(task))
        assertEquals("Find me the best budget phone for my phone swarm that unlocks and has enough memory", job.title)
        compose.setContent {
            DotTheme(accent) { DotScreen(rows = listOf(Row.Theirs(1, "Done.", job)), mood = DotThread.Mood.WORKING, status = job.title, accent = accent, name = "Geegee") }
        }
        // Once on the card and once as the line under the name.
        assertEquals(2, compose.onAllNodesWithText(job.title).fetchSemanticsNodes().size)
    }
}
