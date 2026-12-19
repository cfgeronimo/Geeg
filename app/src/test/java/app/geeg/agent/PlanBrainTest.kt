package app.geeg.agent

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * cfg, Dec 18: "claude login so i can use my weekly usage through geeg". His Claude plan cannot be
 * signed in to inside Geegee, so the brain asks the Claude Code signed in on his laptop, over a
 * link of its own. It is asked only when he picked it, bills nothing, and gives way to the free
 * services whenever the laptop is not there or the plan is at its share.
 */
class PlanBrainTest {

    private data class Call(val key: String, val path: String, val body: String?) {
        val model get() = Regex(""""model":"([^"]+)"""").find(body.orEmpty())?.groupValues?.get(1)
    }

    private val calls = mutableListOf<Call>()
    private val web = mutableListOf<String>()
    private var laptop: (Call) -> HttpReply = { ok("From Claude.") }
    private var keys = mutableMapOf(BrainProvider.PLAN to LINK, BrainProvider.NVIDIA to "nv-key")
    private var picked: BrainChoice? = BrainChoice(BrainProvider.PLAN)
    private var clock = 1_000_000L

    private fun ok(text: String) = HttpReply(200, """{"model":"claude-sonnet-5-5","choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"$text"}}]}""")

    private fun said(code: Int, message: String, retry: Long? = null) = HttpReply(code, """{"error":{"message":"$message"}}""", retry)

    private fun brain(withLaptop: Boolean = true) = CloudBrain(
        key = { keys[it] },
        http = { url, _, _ -> web += url; HttpReply(200, """{"choices":[{"finish_reason":"stop","message":{"content":"From a free one."}}]}""") },
        on = { true },
        private = Private(names = { setOf("Dana") }),
        now = { clock },
        choice = { picked },
        home = if (withLaptop) HomeHttp { key, path, body -> Call(key, path, body).also { calls += it }.let(laptop) } else null,
    )

    private val ask = listOf(BrainMessage("system", "You are a careful researcher."), BrainMessage("user", "Which budget phone has the most RAM?"))

    @Test
    fun hisPlanAnswersOverTheLinkToTheLaptopWhenHePickedIt() = runTest {
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("From Claude.", reply.text)
        assertEquals("Claude plan", reply.provider)
        assertEquals("claude-sonnet-5-5", reply.model)
        val call = calls.single()
        assertEquals(LINK, call.key)
        assertEquals("/chat/completions", call.path)
        assertEquals("claude-sonnet-5-5", call.model)
        assertTrue(""""reasoning_effort":"medium"""" in call.body!!)
        // Nothing went to a service on the internet.
        assertTrue(web.isEmpty())

        // A quick step: the small model, and little thinking spent on it.
        brain().ask(Purpose.QUICK, ask)
        assertEquals("claude-haiku-5-5", calls.last().model)
        assertTrue(""""reasoning_effort":"low"""" in calls.last().body!!)
        // His own model of it goes first.
        picked = BrainChoice(BrainProvider.PLAN, "claude-opus-5-5")
        brain().ask(Purpose.REASON, ask)
        assertEquals("claude-opus-5-5", calls.last().model)
    }

    @Test
    fun itIsNeverAskedUnlessHePickedIt() = runTest {
        picked = null
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("NVIDIA", reply.provider)
        assertTrue(calls.isEmpty())
        Purpose.entries.forEach { purpose -> assertTrue(BrainProvider.order(purpose).none { it.home || it.paid }) }
        // With only the plan linked and not picked, the brain is not ready: his usage is not spent unasked.
        keys.remove(BrainProvider.NVIDIA)
        assertFalse(brain().ready())
        picked = BrainChoice(BrainProvider.PLAN)
        assertTrue(brain().ready())
    }

    @Test
    fun aModelAtItsOwnLimitGivesWayToThePlansNextModel() = runTest {
        laptop = { call ->
            if (call.model == "claude-sonnet-5-5") said(429, "Sonnet 5.5's own limit on your plan is at 85%, so Geegee leaves it to your builds for now.", 1800)
            else ok("From Opus.")
        }
        val brain = brain()
        assertEquals("From Opus.", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).text)
        assertEquals(listOf("claude-sonnet-5-5", "claude-opus-5-5"), calls.map { it.model })
        // Sonnet rests for as long as the laptop said; it is not asked again before that.
        brain.ask(Purpose.REASON, ask)
        assertEquals(listOf("claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5-5"), calls.map { it.model })
        clock += 1_800_001
        brain.ask(Purpose.REASON, ask)
        assertEquals("claude-sonnet-5-5", calls.last { it.model == "claude-sonnet-5-5" }.model)
        assertEquals(2, calls.count { it.model == "claude-sonnet-5-5" })
    }

    @Test
    fun whenThePlanIsAtItsShareTheFreeServicesAnswerAndItsPageSaysWhy() = runTest {
        laptop = { said(429, "Your Claude plan's usage is at 86% this week, so Geegee leaves the rest to your builds for now.", 1800) }
        val brain = brain()
        val reply = brain.ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("NVIDIA", reply.provider)
        val health = brain.health(BrainProvider.PLAN)!!
        assertFalse(health.ok)
        assertEquals("says: Your Claude plan's usage is at 86% this week, so Geegee leaves the rest to your builds for now", health.words)
    }

    @Test
    fun awayFromHomeTheLaptopIsLookedForOnceAMinuteNotBeforeEveryStep() = runTest {
        laptop = { HttpReply(0, "") }
        val brain = brain()
        assertEquals("NVIDIA", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).provider)
        assertEquals(1, calls.size)
        assertTrue("could not be reached" in brain.health(BrainProvider.PLAN)!!.words)
        // The next steps of the job go straight to the free services.
        repeat(3) { brain.ask(Purpose.QUICK, ask) }
        assertEquals(1, calls.size)
        clock += CloudBrain.HOME_REST_MS + 1
        brain.ask(Purpose.QUICK, ask)
        assertEquals(2, calls.size)
    }

    @Test
    fun aRunThatTookTooLongDoesNotTryThePlansNextModel() = runTest {
        laptop = { said(504, "Claude took too long to answer.") }
        val brain = brain()
        assertEquals("NVIDIA", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).provider)
        assertEquals(1, calls.size)
        assertEquals("says: Claude took too long to answer", brain.health(BrainProvider.PLAN)!!.words)
    }

    @Test
    fun aLaptopThatIsNotSignedInWithThePlanSaysSo() = runTest {
        laptop = { said(503, "Claude Code on the laptop is not signed in with your plan. Sign in there with the Claude plan.", 60) }
        val brain = brain()
        assertEquals("NVIDIA", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).provider)
        assertEquals("says: Claude Code on the laptop is not signed in with your plan. Sign in there with the Claude plan", brain.health(BrainProvider.PLAN)!!.words)
    }

    @Test
    fun nothingPersonalGoesToThePlanEither() = runTest {
        val reply = brain().ask(Purpose.REASON, listOf(BrainMessage("user", "What should I get Dana for her birthday?")))
        assertTrue(reply is BrainReply.Failed && reply.why == BrainReply.Why.PRIVATE)
        assertTrue(calls.isEmpty())
        assertTrue(web.isEmpty())
    }

    @Test
    fun itsTestAsksTheSmallModelAndAPlanThatIsNotLinkedSaysSo() = runTest {
        val health = brain().check(BrainProvider.PLAN)
        assertTrue(health.ok)
        assertEquals("claude-haiku-5-5", calls.single().model)
        keys.remove(BrainProvider.PLAN)
        assertEquals("is not linked to the laptop yet", brain().check(BrainProvider.PLAN).words)
    }

    @Test
    fun itsModelsAndWhatItSaysAboutItselfComeOverTheLink() = runTest {
        laptop = { call ->
            when (call.path) {
                "/models" -> HttpReply(200, """{"data":[{"id":"claude-fable-5-2","display_name":"Fable 5.2"},{"id":"claude-opus-5-5","display_name":"Opus 5.5"},{"id":"claude-sonnet-5-5","display_name":"Sonnet 5.5"}]}""")
                "/status" -> HttpReply(200, """{"ready":true,"line":"Signed in with your Claude plan. This week's usage is at 58%.","addresses":["192.168.1.44:8780"]}""")
                else -> HttpReply(404, "")
            }
        }
        val brain = brain()
        // Its own picks first, then the rest.
        assertEquals(listOf("claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2"), brain.models(BrainProvider.PLAN)!!.map { it.id })
        assertEquals("Signed in with your Claude plan. This week's usage is at 58%.", brain.homeLine(BrainProvider.PLAN))
        // It also says where the laptop is today, so a link with an older address can follow it.
        assertEquals(listOf("192.168.1.44:8780"), brain.homeStatus(BrainProvider.PLAN)!!.addresses)
        assertTrue(calls.all { it.body == null })
        // Only a service on the laptop has such a line; and without the laptop there is none.
        assertNull(brain.homeLine(BrainProvider.NVIDIA))
        laptop = { HttpReply(0, "") }
        assertNull(brain.homeLine(BrainProvider.PLAN))
    }

    @Test
    fun aLinkTheLaptopNoLongerKnowsIsNotTriedAgainUntilItIsLinkedAnew() = runTest {
        laptop = { HttpReply(401, "") }
        val brain = brain()
        assertEquals("NVIDIA", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).provider)
        assertTrue("link it again from the laptop" in brain.health(BrainProvider.PLAN)!!.words)
        brain.ask(Purpose.REASON, ask)
        assertEquals(1, calls.size)
        brain.forget(BrainProvider.PLAN)
        laptop = { ok("Back.") }
        assertEquals("Back.", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).text)
    }

    @Test
    fun whereThereIsNoWayToALaptopTheFreeServicesAnswer() = runTest {
        assertEquals("NVIDIA", (brain(withLaptop = false).ask(Purpose.REASON, ask) as BrainReply.Text).provider)
    }

    private companion object {
        val LINK = "t".repeat(43) + "@192.168.1.30:8780"
    }
}
