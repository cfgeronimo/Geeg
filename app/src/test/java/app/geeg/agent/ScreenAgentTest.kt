package app.geeg.agent

import app.geeg.tools.InstalledApp
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** A task inside another app, one look and one action at a time (cfg, Dec 18: "use my phone for anything I ask"). */
class ScreenAgentTest {

    private val chrome = InstalledApp("Chrome", "com.android.chrome")
    private val mail = InstalledApp("gmail", "com.google.android.gm")
    private val apps = listOf(chrome, mail, InstalledApp("Settings", "com.android.settings"), InstalledApp("disc", "com.discord"))

    private val search = ScreenLook("com.android.chrome", listOf(ScreenItem(1, "Search or type URL", editable = true), ScreenItem(2, "Tabs", tappable = true)))
    private val results = ScreenLook("com.android.chrome", listOf(ScreenItem(1, "Best cheap phones - Wired", tappable = true), ScreenItem(2, "Shopping", tappable = true)))

    private class Screen(vararg looks: ScreenLook) : ScreenView {
        private val looks = looks.toMutableList()
        val did = mutableListOf<String>()
        var access = true
        var isLocked = false
        override fun locked() = isLocked

        /** Looks served first, one each: what is in front while the app is still coming up. */
        val before = mutableListOf<ScreenLook>()
        override fun look(): ScreenLook? = if (!access) null else if (before.isNotEmpty()) before.removeAt(0) else looks.first()
        private fun next(what: String): Boolean { did += what; if (looks.size > 1) looks.removeAt(0); return true }
        override fun tap(index: Int) = next("tap $index")
        override fun type(index: Int, text: String) = next("type $index $text")
        override fun scroll(down: Boolean) = next("scroll ${if (down) "down" else "up"}")
        override fun back() = next("back")
        override fun open(packageName: String): Boolean { did += "open $packageName"; return true }
    }

    private val prompts = mutableListOf<List<BrainMessage>>()
    private fun brain(vararg replies: String) = object : Brain {
        private val left = replies.toMutableList()
        override suspend fun ready() = true
        override suspend fun ask(purpose: Purpose, messages: List<BrainMessage>, maxTokens: Int): BrainReply {
            prompts += messages
            return BrainReply.Text(if (left.size > 1) left.removeAt(0) else left.first(), "Kilo", "model")
        }
    }

    private val asked = mutableListOf<String>()
    private var yes = true
    private fun agent(brain: Brain, screen: Screen, sight: ScreenSight = ScreenSight.PUBLIC) =
        ScreenAgent(brain, screen, sight = { sight }, confirm = { q -> asked += q; yes }, pause = {}, own = setOf("app.geegee"))

    private val task = ScreenTask(chrome, "search for the best cheap phones")

    @Test
    fun itOpensTheAppThenLooksAndActsUntilTheBrainSaysItIsDone() = runTest {
        val screen = Screen(search, results)
        val steps = mutableListOf<String>()
        val outcome = agent(
            brain("""{"action":"type","index":1,"text":"best cheap phones"}""", """{"action":"done","say":"The results for best cheap phones are on screen."}"""),
            screen,
        ).run(task) { steps += it }

        assertEquals(listOf("open com.android.chrome", "type 1 best cheap phones"), screen.did)
        assertEquals(ScreenAgent.Outcome.Done("The results for best cheap phones are on screen.", listOf("typed \"best cheap phones\" into \"Search or type URL\"")), outcome)
        assertEquals(listOf("Opening Chrome", "Step 1: typed \"best cheap phones\" into \"Search or type URL\""), steps)
    }

    @Test
    fun theBrainGetsTheGoalTheStepsSoFarAndTheScreenAsNumberedLines() = runTest {
        agent(brain("""{"action":"type","index":1,"text":"best cheap phones"}""", """{"action":"done","say":"ok"}"""), Screen(search, results)).run(task) {}

        val second = prompts[1]
        assertEquals("Goal: search for the best cheap phones\nSteps so far:\n1. typed \"best cheap phones\" into \"Search or type URL\"", second[1].text)
        assertEquals("App on screen: com.android.chrome\nScreen:\n[1] \"Best cheap phones - Wired\" (tap)\n[2] \"Shopping\" (tap)", second[2].text)
        // The goal is cfg's own words and is screened; an allowed app's screen is public text.
        assertTrue(!second[1].fromWeb && second[2].fromWeb)
        assertEquals("App on screen: com.android.chrome\nScreen:\n[1] \"Search or type URL\" (type)\n[2] \"Tabs\" (tap)", prompts[0][2].text)
    }

    @Test
    fun aTapThatPaysWaitsForCfgsYes() = runTest {
        val checkout = ScreenLook("com.android.chrome", listOf(ScreenItem(1, "Place order", tappable = true), ScreenItem(2, "Edit cart", tappable = true)))
        val screen = Screen(checkout)
        yes = false
        val outcome = agent(brain("""{"action":"tap","index":1}"""), screen).run(task) {}
        assertEquals(listOf("Tap \"Place order\" in Chrome?"), asked)
        assertEquals(listOf("open com.android.chrome"), screen.did)
        assertEquals(ScreenAgent.Outcome.Stopped("Okay, I didn't tap \"Place order\".", emptyList()), outcome)

        yes = true
        val allowed = Screen(checkout)
        agent(brain("""{"action":"tap","index":1}""", """{"action":"done","say":"Ordered."}"""), allowed).run(task) {}
        assertEquals(listOf("open com.android.chrome", "tap 1"), allowed.did)
    }

    @Test
    fun anAppWhoseScreenIsPrivateIsNeverShownToTheBrain() = runTest {
        val screen = Screen(ScreenLook("com.google.android.gm", listOf(ScreenItem(1, "Inbox", tappable = true))))
        val outcome = agent(brain("""{"action":"done","say":"x"}"""), screen).run(ScreenTask(mail, "read the newest message")) {}
        assertTrue(outcome is ScreenAgent.Outcome.Stopped)
        assertTrue(prompts.isEmpty() && screen.did.isEmpty())
        // An app that never shows itself (the mail app is in front instead) is not looked at either.
        val wandered = Screen(ScreenLook("com.google.android.gm", listOf(ScreenItem(1, "Compose", tappable = true))))
        val stopped = agent(brain("""{"action":"tap","index":1}"""), wandered).run(task) {}
        assertEquals(ScreenAgent.Outcome.Stopped("Chrome didn't come to the front, so I stopped.", emptyList()), stopped)
        assertTrue(prompts.isEmpty())
    }

    @Test
    fun aTaskThatWandersIntoAPrivateAppStopsThere() = runTest {
        // A link in the browser opens the mail app: its screen is not the brain's to see.
        val inMail = ScreenLook("com.google.android.gm", listOf(ScreenItem(1, "Compose", tappable = true)))
        val screen = Screen(results, inMail)
        val outcome = agent(brain("""{"action":"tap","index":1}"""), screen).run(task) {}
        assertEquals("That took me into an app whose screen I don't look at (com.google.android.gm), so I stopped there.", (outcome as ScreenAgent.Outcome.Stopped).why)
        assertEquals(1, prompts.size)
    }

    @Test
    fun withScreenReadingOffNothingIsOpenedOrSent() = runTest {
        val screen = Screen(search)
        val outcome = agent(brain("""{"action":"done","say":"x"}"""), screen, sight = ScreenSight.NONE).run(task) {}
        assertTrue(outcome is ScreenAgent.Outcome.Stopped && screen.did.isEmpty() && prompts.isEmpty())
    }

    @Test
    fun itNeverTypesIntoAPasswordBox() = runTest {
        val login = ScreenLook("com.android.chrome", listOf(ScreenItem(1, "Password", editable = true, password = true)))
        val screen = Screen(login)
        val outcome = agent(brain("""{"action":"type","index":1,"text":"hunter2"}"""), screen).run(task) {}
        assertEquals(listOf("open com.android.chrome"), screen.did)
        assertEquals("That needs a password, which I never type. It's yours to enter.", (outcome as ScreenAgent.Outcome.Stopped).why)
    }

    @Test
    fun itStopsWhenItKeepsDoingTheSameThing() = runTest {
        val screen = Screen(results)
        val outcome = agent(brain("""{"action":"tap","index":2}"""), screen).run(task) {}
        assertEquals(listOf("open com.android.chrome", "tap 2", "tap 2"), screen.did)
        assertEquals("I kept trying the same thing and nothing changed, so I stopped.", (outcome as ScreenAgent.Outcome.Stopped).why)
    }

    @Test
    fun aReplyThatIsNoActionIsAskedForAgainOnceThenItStops() = runTest {
        val screen = Screen(results)
        val outcome = agent(brain("I think you should tap the first result."), screen).run(task) {}
        assertEquals(2, prompts.size)
        assertEquals("I couldn't work out the next step.", (outcome as ScreenAgent.Outcome.Stopped).why)
    }

    @Test
    fun oneMissingAnswerFromTheBrainIsAskedForAgain() = runTest {
        // N30, Dec 18: the free model answered a step with nothing; the job stopped though the next try would have worked.
        var calls = 0
        val flaky = object : Brain {
            override suspend fun ready() = true
            override suspend fun ask(purpose: Purpose, messages: List<BrainMessage>, maxTokens: Int): BrainReply =
                if (++calls == 1) BrainReply.Failed(BrainReply.Why.UNREACHABLE, "empty") else BrainReply.Text("""{"action":"done","say":"Found it."}""", "Kilo", "model")
        }
        assertEquals(ScreenAgent.Outcome.Done("Found it.", emptyList()), agent(flaky, Screen(results)).run(task) {})
        // Twice in a row it gives up and says so.
        val dead = object : Brain {
            override suspend fun ready() = true
            override suspend fun ask(purpose: Purpose, messages: List<BrainMessage>, maxTokens: Int): BrainReply = BrainReply.Failed(BrainReply.Why.UNREACHABLE, "empty")
        }
        assertEquals("The brain didn't answer, so I stopped.", (agent(dead, Screen(results)).run(task) {} as ScreenAgent.Outcome.Stopped).why)
    }

    @Test
    fun itWaitsForTheAppToComeToTheFrontBeforeItLooks() = runTest {
        // N30, Dec 18: Chrome was still opening, the screen in front was Geegee's own, and the job stopped as if it had strayed.
        val geegee = ScreenLook("app.geegee", listOf(ScreenItem(1, "Message Geegee", editable = true)))
        val screen = Screen(search, results).apply { before += listOf(geegee, geegee) }
        val outcome = agent(brain("""{"action":"type","index":1,"text":"cheap phones"}""", """{"action":"done","say":"Searched."}"""), screen).run(task) {}
        assertEquals(ScreenAgent.Outcome.Done("Searched.", listOf("typed \"cheap phones\" into \"Search or type URL\"")), outcome)
        // The brain never saw Geegee's own screen.
        assertTrue(prompts.none { p -> p.any { it.text.contains("app.geegee") } })
    }

    @Test
    fun anAppThatNeverComesToTheFrontEndsTheJob() = runTest {
        val geegee = ScreenLook("app.geegee", listOf(ScreenItem(1, "Message Geegee", editable = true)))
        val outcome = agent(brain("""{"action":"done","say":"x"}"""), Screen(geegee)).run(task) {}
        assertEquals("Chrome didn't come to the front, so I stopped.", (outcome as ScreenAgent.Outcome.Stopped).why)
        assertTrue(prompts.isEmpty())
    }

    @Test
    fun withThePhoneLockedItSaysSoAndTouchesNothing() = runTest {
        // N30, Dec 18: the phone had gone to sleep; the job opened Chrome behind the lock screen and then stopped with a riddle.
        val screen = Screen(search).apply { isLocked = true }
        val outcome = agent(brain("""{"action":"done","say":"x"}"""), screen).run(task) {}
        assertEquals("Your phone is locked, so I can't do that on its screen. Unlock it and ask me again.", (outcome as ScreenAgent.Outcome.Stopped).why)
        assertTrue(screen.did.isEmpty() && prompts.isEmpty())
    }

    @Test
    fun withScreenAccessOffItSaysSo() = runTest {
        val screen = Screen(search).apply { access = false }
        val outcome = agent(brain("""{"action":"done","say":"x"}"""), screen).run(task) {}
        assertTrue((outcome as ScreenAgent.Outcome.Stopped).why.startsWith("Screen access is off"))
    }

    @Test
    fun aTaskInsideAnAppIsHeardWhenTheAppIsOnThePhone() {
        assertEquals(ScreenTask(chrome, "search for the best cheap phones"), ScreenTask.parse("Open Chrome and search for the best cheap phones.", apps))
        assertEquals("turn on dark mode", ScreenTask.parse("in settings, turn on dark mode", apps)?.goal)
        assertEquals("com.discord", ScreenTask.parse("go to discord and check the announcements channel", apps)?.app?.packageName)
        assertEquals("find the cheapest flight to Denver", ScreenTask.parse("use Chrome to find the cheapest flight to Denver", apps)?.goal)
        // The recogniser often drops the "and" (N30, Dec 18: "open chrome search for the best cheap phones").
        assertEquals(ScreenTask(chrome, "search for the best cheap phones"), ScreenTask.parse("open chrome search for the best cheap phones", apps))
        assertEquals("turn on dark mode", ScreenTask.parse("open settings then turn on dark mode", apps)?.goal)
        // No such app, or nothing to do in it.
        assertNull(ScreenTask.parse("open the door and let the dog out", apps))
        assertNull(ScreenTask.parse("open chrome", apps))
        assertNull(ScreenTask.parse("research phones and compare them", apps))
        assertNull(ScreenTask.parse("in general, what is a good phone", apps))
    }
}
