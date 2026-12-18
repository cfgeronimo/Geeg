package app.geeg.agent

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * cfg, Dec 18: "a free alternative that works as well if not better than GPTs", and "coding tasks
 * should swap its built in model to the right one". The free brain is a chain of free services
 * that serve strong models; which one is asked first depends on the kind of work.
 */
class FreeBrainTest {

    private data class Sent(val url: String, val key: String?, val model: String, val body: String)

    private val sent = mutableListOf<Sent>()
    private var answers: (Sent) -> HttpReply = { ok("fine") }
    private var keys = mutableMapOf(FreeProvider.NVIDIA to "nv-key", FreeProvider.GOOGLE to "g-key")
    private var switchedOn = true
    private var keylessAllowed = false
    private var clock = 1_000_000L

    private fun ok(text: String) = HttpReply(200, """{"choices":[{"message":{"role":"assistant","content":${kotlinx.serialization.json.JsonPrimitive(text)}}}]}""")

    private fun brain() = FreeBrain(
        key = { keys[it] },
        http = { url, key, body ->
            val model = Regex(""""model":"([^"]+)"""").find(body)!!.groupValues[1]
            Sent(url, key, model, body).also { sent += it }.let(answers)
        },
        on = { switchedOn },
        keyless = { keylessAllowed },
        private = Private(names = { setOf("Dana") }),
        now = { clock },
    )

    private val ask = listOf(BrainMessage("system", "You are a careful researcher."), BrainMessage("user", "Which budget phone has the most RAM?"))

    @Test
    fun codeGoesToTheCodingModelFirstAndReasoningToTheStrongestThinker() = runTest {
        val code = brain().ask(Purpose.CODE, ask) as BrainReply.Text
        assertEquals(FreeProvider.NVIDIA.models.getValue(Purpose.CODE).first(), code.model)
        assertEquals("https://integrate.api.nvidia.com/v1/chat/completions", sent.last().url)
        assertEquals("nv-key", sent.last().key)

        val reason = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("fine", reason.text)
        assertEquals(FreeProvider.GOOGLE.models.getValue(Purpose.REASON).first(), reason.model)
        assertEquals("Google", reason.provider)
    }

    @Test
    fun aServiceWithoutAKeyIsPassedOver() = runTest {
        keys.remove(FreeProvider.GOOGLE)
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("NVIDIA", reply.provider)
        assertEquals(1, sent.size)
    }

    @Test
    fun aServiceThatIsOutOfItsFreeQuotaIsLeftAloneForAWhile() = runTest {
        answers = { if ("googleapis" in it.url) HttpReply(429, """{"error":{"message":"quota"}}""") else ok("from nvidia") }
        val brain = brain()
        assertEquals("from nvidia", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).text)
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        // Not asked again while it rests.
        assertTrue(sent.none { "googleapis" in it.url })
        clock += FreeBrain.REST_MS + 1
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        assertTrue(sent.first().url.contains("googleapis"))
    }

    @Test
    fun aModelTheServiceNoLongerHasGivesWayToItsNextOne() = runTest {
        val first = FreeProvider.NVIDIA.models.getValue(Purpose.CODE)[0]
        answers = { if (it.model == first) HttpReply(404, """{"error":"no such model"}""") else ok("second model") }
        val reply = brain().ask(Purpose.CODE, ask) as BrainReply.Text
        assertEquals(FreeProvider.NVIDIA.models.getValue(Purpose.CODE)[1], reply.model)
    }

    @Test
    fun whenEveryServiceFailsItSaysSoInsteadOfInventingAnAnswer() = runTest {
        answers = { HttpReply(0, "") }
        val reply = brain().ask(Purpose.REASON, ask)
        assertTrue(reply is BrainReply.Failed && reply.why == BrainReply.Why.UNREACHABLE)
    }

    @Test
    fun nothingPersonalIsEverSent() = runTest {
        val reply = brain().ask(Purpose.REASON, listOf(BrainMessage("user", "what should I get Dana for her birthday")))
        assertTrue(reply is BrainReply.Failed && reply.why == BrainReply.Why.PRIVATE)
        assertTrue(sent.isEmpty())
    }

    @Test
    fun whatWasReadOnTheWebIsNotTakenForCfgsOwn() = runTest {
        // A shop's page has its phone number and mailbox on it: public text, read for the job.
        val page = BrainMessage("user", "Sources:\n[1] Call 415-555-0137 or write to sales@example.com. Dana says: great phone.", fromWeb = true)
        val reply = brain().ask(Purpose.REASON, ask + page)
        assertTrue(reply.toString(), reply is BrainReply.Text)
        // One user message goes out: the task, then what was read.
        assertTrue(sent.last().body.contains("Which budget phone has the most RAM?\\n\\nSources:"))
        // cfg's own words beside it are screened as ever.
        sent.clear()
        val own = brain().ask(Purpose.REASON, listOf(BrainMessage("user", "what should I get Dana for her birthday"), page))
        assertTrue(own is BrainReply.Failed && own.why == BrainReply.Why.PRIVATE)
        assertTrue(sent.isEmpty())
    }

    @Test
    fun theAppsOwnInstructionsAreNotWhatIsScreened() = runTest {
        // N30, Dec 18: the screen agent's rules say "never enter a password", and that word held every step back.
        val rules = BrainMessage("system", "Never enter a password or payment details.")
        assertTrue(brain().ask(Purpose.REASON, listOf(rules, BrainMessage("user", "Goal: search for cheap phones"))) is BrainReply.Text)
        // What cfg said is still screened.
        val own = brain().ask(Purpose.REASON, listOf(rules, BrainMessage("user", "Goal: type my password hunter2")))
        assertTrue(own is BrainReply.Failed && own.why == BrainReply.Why.PRIVATE)
    }

    @Test
    fun switchedOffNothingIsSent() = runTest {
        switchedOn = false
        val brain = brain()
        assertFalse(brain.ready())
        val reply = brain.ask(Purpose.REASON, ask)
        assertTrue(reply is BrainReply.Failed && reply.why == BrainReply.Why.OFF)
        assertTrue(sent.isEmpty())
    }

    @Test
    fun theServiceThatNeedsNoAccountIsOnlyUsedWhenCfgAllowsIt() = runTest {
        keys.clear()
        assertFalse(brain().ready())
        assertTrue(brain().ask(Purpose.REASON, ask) is BrainReply.Failed)
        keylessAllowed = true
        assertTrue(brain().ready())
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals(FreeProvider.KILO.label, reply.provider)
        assertEquals(null, sent.last().key)
    }

    @Test
    fun whatTheModelThoughtOutLoudIsNotPartOfItsAnswer() = runTest {
        answers = { ok("<think>the user wants RAM figures</think>\nThe Moto G has 8 GB.") }
        assertEquals("The Moto G has 8 GB.", (brain().ask(Purpose.REASON, ask) as BrainReply.Text).text)
    }

    @Test
    fun theRequestIsAPlainChatCompletion() {
        val body = BrainWire.request("some/model", ask, maxTokens = 700)
        assertEquals(
            """{"model":"some/model","messages":[{"role":"system","content":"You are a careful researcher."},{"role":"user","content":"Which budget phone has the most RAM?"}],"max_tokens":700,"temperature":0.3,"stream":false}""",
            body,
        )
        assertEquals("hi", BrainWire.answer("""{"choices":[{"message":{"content":"hi"}}]}"""))
        assertEquals(null, BrainWire.answer("""{"choices":[]}"""))
        assertEquals(null, BrainWire.answer("not json"))
    }
}
