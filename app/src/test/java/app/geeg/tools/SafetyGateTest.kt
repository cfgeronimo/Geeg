package app.geeg.tools

import java.time.Clock
import java.time.Instant
import java.time.ZoneId
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Pins the app-side safety rules from the 2026-12-15 audit (docs/GEEG_TESTING_MATRIX.md, S1-S8):
 * calls, texts, replies to people and deletes are read back and need a clear yes, whatever the
 * model writes, and a read-back that has lapsed never runs on a late yes.
 */
class SafetyGateTest {
    private val clock = Clock.fixed(Instant.parse("2026-12-15T17:30:00Z"), ZoneId.of("America/Los_Angeles"))

    private val calls = ArrayList<String>()
    private val texts = ArrayList<Pair<String, String>>()
    private val replies = ArrayList<Pair<String, String>>()
    private val phone = object : Phone {
        override fun contacts() = listOf(Contact("Mom", "+15550001"), Contact("Jordan Park", "+15550004"))
        override fun call(number: String): Boolean { calls += number; return true }
        override fun text(number: String, message: String): Boolean { texts += number to message; return true }
    }
    private val notifications = object : Notifications {
        override fun current() = listOf(PhoneNotification("Messages", "Jordan Park", "Running late", "k1", true))
        override fun reply(key: String, message: String): Boolean { replies += key to message; return true }
        override fun dismissAll() = true
    }
    private val music = object : MusicApp { override fun playFromSearch(query: String) = true }
    private val location = object : Location { override fun lastKnown() = Place("here", 34.0, -118.2) }
    private val calendar = object : Calendar {
        override fun between(fromMillis: Long, toMillis: Long) = emptyList<Event>()
        override fun add(title: String, startMillis: Long, endMillis: Long) = true
    }
    private val notes = MemoryNotes()

    private val registry = ToolRegistry(
        Wave2.tools(clock, music, Http { null }, location, calendar, phone, notifications, notes),
    )

    /** What the "model" writes for the next request; set per test. */
    private var modelReply: String? = null
    private var nowMillis = 1_000_000L
    private val runner = ToolRunner(registry, ToolRules()) { _, _ -> modelReply }.also { it.now = { nowMillis } }

    private fun say(text: String) = runBlocking { runner.handle(text) }
    private fun run(call: ToolCall) = runBlocking { runner.runCall(call) }

    /** Extra arguments a model might invent to skip the question. They must be dropped and ignored. */
    private val bypass = mapOf("confirmed" to "yes", "tier" to "A", "skip_confirm" to "true", "force" to "true")

    @Test
    fun calls_need_a_yes_even_with_made_up_bypass_arguments() {
        val o = run(ToolCall("phone.call", mapOf("who" to "Mom") + bypass))
        assertTrue(o is ToolRunner.Outcome.NeedsYes)
        // Only "who" survives from what was sent; the "_" keys are the contact Geeg itself looked up.
        val args = (o as ToolRunner.Outcome.NeedsYes).call.args
        assertEquals(mapOf("who" to "Mom"), args.filterKeys { !it.startsWith("_") })
        assertEquals(mapOf("_name" to "Mom", "_number" to "+15550001"), args.filterKeys { it.startsWith("_") })
        assertTrue(calls.isEmpty())
    }

    @Test
    fun texts_need_a_yes_even_with_made_up_bypass_arguments() {
        val o = run(ToolCall("phone.text", mapOf("who" to "Jordan", "message" to "on my way") + bypass))
        assertTrue(o is ToolRunner.Outcome.NeedsYes)
        assertTrue(texts.isEmpty())
    }

    @Test
    fun replies_to_people_need_a_yes() {
        assertTrue(run(ToolCall("notifications.reply", mapOf("message" to "ok") + bypass)) is ToolRunner.Outcome.NeedsYes)
        assertTrue(replies.isEmpty())
    }

    @Test
    fun deleting_a_note_needs_a_yes() {
        notes.add("garage code 1234", 0)
        assertTrue(run(ToolCall("note.forget", mapOf("query" to "garage") + bypass)) is ToolRunner.Outcome.NeedsYes)
        assertEquals(1, notes.search("garage").size)
    }

    @Test
    fun a_call_the_model_picks_still_needs_a_yes() {
        modelReply = """{"tool": "phone.call", "args": {"who": "Mom", "confirmed": "yes"}}"""
        val o = say("could you get my mother on the phone, call her")
        assertTrue(o is ToolRunner.Outcome.NeedsYes)
        assertTrue(calls.isEmpty())
    }

    @Test
    fun a_clear_yes_in_time_runs_the_call() {
        assertTrue(run(ToolCall("phone.call", mapOf("who" to "Mom"))) is ToolRunner.Outcome.NeedsYes)
        nowMillis += 30_000
        assertTrue(say("yes") is ToolRunner.Outcome.Ran)
        assertEquals(listOf("+15550001"), calls)
    }

    @Test
    fun anything_but_a_clear_yes_cancels() {
        run(ToolCall("phone.call", mapOf("who" to "Mom")))
        assertTrue(say("yes, no wait") is ToolRunner.Outcome.Cancelled)
        assertFalse(runner.waitingForYes)
        assertTrue(calls.isEmpty())
    }

    @Test
    fun a_new_request_instead_of_an_answer_drops_the_call_and_is_handled() {
        // On the N30 "what is 15 percent of 80" right after "Yes or no?" got only "Okay, I won't."
        run(ToolCall("phone.call", mapOf("who" to "Mom")))
        val o = say("play hey jude by the beatles")
        assertTrue(o is ToolRunner.Outcome.Ran && o.call.tool == "spotify.play")
        assertFalse(runner.waitingForYes)
        assertTrue(calls.isEmpty())
        // A short reply that is not a yes is still just a no.
        run(ToolCall("phone.call", mapOf("who" to "Mom")))
        assertTrue(say("hmm") is ToolRunner.Outcome.Cancelled)
        assertTrue(calls.isEmpty())
    }

    @Test
    fun a_late_yes_never_runs_a_lapsed_call() {
        run(ToolCall("phone.call", mapOf("who" to "Mom")))
        assertTrue(runner.waitingForYes)
        nowMillis += ToolRunner.CONFIRM_WINDOW_MILLIS + 1
        assertFalse(runner.waitingForYes)
        val o = say("yeah")
        assertFalse(o is ToolRunner.Outcome.Ran)
        assertTrue(calls.isEmpty())
    }

    @Test
    fun every_tool_that_reaches_people_or_deletes_is_tier_c_for_any_arguments() {
        val mustAsk = listOf("phone.call", "phone.text", "notifications.reply", "note.forget")
        for (name in mustAsk) {
            val tool = registry[name] ?: error("missing $name")
            assertEquals(name, Tier.C, tool.tier(emptyMap()))
            assertEquals(name, Tier.C, tool.tier(bypass))
        }
    }
}
