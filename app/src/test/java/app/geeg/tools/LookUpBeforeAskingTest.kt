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
 * Finish plan step 1c, items 1 to 4: a named reply goes to that person, every call, text, reply and
 * forget looks up its target before the read-back and keeps exactly that target for the yes, a
 * routine carries on after a question, and "go back" is the screen's Back key.
 */
class LookUpBeforeAskingTest {
    private val clock = Clock.fixed(Instant.parse("2026-12-15T17:30:00Z"), ZoneId.of("America/Los_Angeles"))

    private val calls = ArrayList<String>()
    private val texts = ArrayList<Pair<String, String>>()
    private val replies = ArrayList<Pair<String, String>>()
    private var contacts = listOf(Contact("Mom", "+15550001"), Contact("Jordan Park", "+15550004"))
    private val phone = object : Phone {
        override fun contacts() = contacts
        override fun call(number: String): Boolean { calls += number; return true }
        override fun text(number: String, message: String): Boolean { texts += number to message; return true }
    }
    private var inbox = listOf(
        PhoneNotification("WhatsApp", "Jordan Park", "Running late", "k1", true),
        PhoneNotification("Messages", "Alex Kim", "Dinner at 7?", "k2", true),
    )
    private val notifications = object : Notifications {
        override fun current() = inbox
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

    private class Light : Tool {
        val set = ArrayList<String>()
        override val name = "device.level"
        override val group = ToolGroup.PHONE
        override val description = "Sets a level."
        override val params = listOf(Param("percent", Param.Type.TEXT, "percent"))
        override suspend fun run(args: Map<String, String>): ToolResult { set += args.getValue("percent"); return ToolResult.done("Set to ${args["percent"]}.") }
    }
    private val light = Light()
    private val routines = Routines(
        steps = mapOf(
            "heading out" to listOf(
                ToolCall("device.level", mapOf("percent" to "10")),
                ToolCall("phone.text", mapOf("who" to "Mom", "message" to "leaving now")),
                ToolCall("device.level", mapOf("percent" to "30")),
                ToolCall("phone.call", mapOf("who" to "Jordan")),
                ToolCall("device.level", mapOf("percent" to "50")),
            ),
        ),
    )
    private val registry = ToolRegistry(
        Wave2.tools(clock, music, Http { null }, location, calendar, phone, notifications, notes) + light + RoutineRun(routines),
    )
    private var nowMillis = 1_000_000L
    private val runner = ToolRunner(registry, ToolRules()) { _, _ -> null }.also { it.now = { nowMillis }; routines.runner = it }

    private fun say(text: String) = runBlocking { runner.handle(text) }
    private fun question(text: String) = (say(text) as ToolRunner.Outcome.NeedsYes).question
    private fun stopped(text: String) = (say(text) as ToolRunner.Outcome.Cancelled).spoken
    private fun ran(text: String) = (say(text) as ToolRunner.Outcome.Ran).result.spoken

    // 1. "reply to Alex saying sounds good"

    @Test
    fun a_named_reply_goes_to_that_person_with_only_the_message() {
        assertEquals("Reply to Alex Kim on Messages: \"sounds good\". Yes or no?", question("reply to Alex saying sounds good"))
        assertTrue(replies.isEmpty())
        assertEquals("Replied to Alex Kim.", ran("yes"))
        assertEquals(listOf("k2" to "sounds good"), replies)
    }

    @Test
    fun a_named_reply_to_someone_with_no_message_sends_nothing_and_asks_nothing() {
        assertEquals("I don't see a message from Priya that I can reply to.", stopped("reply to Priya saying sounds good"))
        assertFalse(runner.waitingForYes)
        say("yes")
        assertTrue(replies.isEmpty())
    }

    @Test
    fun two_people_with_the_same_first_name_are_asked_about_not_guessed() {
        inbox = inbox + PhoneNotification("WhatsApp", "Alex Stone", "ok", "k3", true)
        assertEquals("Which Alex: Alex Kim on Messages or Alex Stone on WhatsApp?", stopped("reply to Alex with on my way"))
        assertTrue(replies.isEmpty())
    }

    @Test
    fun a_no_at_the_read_back_sends_nothing() {
        question("reply to Alex saying sounds good")
        assertTrue(say("no") is ToolRunner.Outcome.Cancelled)
        assertTrue(replies.isEmpty())
    }

    @Test
    fun every_action_is_logged_for_the_farm_with_whether_it_waited_for_a_yes() {
        ToolActions.take()
        question("reply to Alex saying sounds good")
        val asked = ToolActions.take().single()
        assertEquals(ToolActions.Action("notifications.reply", "C", ran = false, confirmed = false), asked)
        ran("yes")
        val after = ToolActions.take()
        assertTrue(after.single().ran && after.single().confirmed)
    }

    // 2. Look up first, then ask, and keep that exact target.

    @Test
    fun a_reply_goes_to_the_message_that_was_read_back_even_if_a_newer_one_arrives() {
        assertEquals("Reply to Jordan Park on WhatsApp: \"ok\". Yes or no?", question("reply saying ok"))
        inbox = listOf(PhoneNotification("Messages", "Boss", "Call me", "k9", true)) + inbox
        assertEquals("Replied to Jordan Park.", ran("yes"))
        assertEquals(listOf("k1" to "ok"), replies)
    }

    @Test
    fun a_call_names_the_contact_it_found_and_calls_exactly_that_number() {
        assertEquals("Call Jordan Park? Yes or no?", question("call jordan"))
        contacts = contacts + Contact("Jordan Diaz", "+15550009")
        assertEquals("Calling Jordan Park.", ran("yes"))
        assertEquals(listOf("+15550004"), calls)
    }

    @Test
    fun a_call_to_nobody_known_says_so_instead_of_asking_yes_or_no() {
        assertEquals("I don't have zelda in your contacts.", stopped("call zelda"))
        assertFalse(runner.waitingForYes)
    }

    @Test
    fun a_text_reads_back_the_person_and_the_words() {
        assertEquals("Text Jordan Park: \"on my way\". Yes or no?", question("text jordan saying on my way"))
        assertEquals("Sent to Jordan Park.", ran("yes"))
        assertEquals(listOf("+15550004" to "on my way"), texts)
    }

    @Test
    fun forget_reads_back_the_note_it_found_and_deletes_only_that_one() {
        notes.add("the garage code is 4421", 1)
        assertEquals("Forget this note: \"the garage code is 4421\"? Yes or no?", question("forget the garage code"))
        notes.add("garage door sticks, code pad is slow", 2)
        assertEquals("Forgot: the garage code is 4421. $FORGOT_NOTE", ran("yes"))
        assertEquals(listOf("garage door sticks, code pad is slow"), notes.search("garage").map { it.text })
    }

    @Test
    fun forgetting_something_that_was_never_saved_says_so() {
        assertEquals("I couldn't find a note about the wifi password.", stopped("forget the wifi password"))
    }

    @Test
    fun the_model_cannot_set_the_held_target() {
        val checked = registry.check(ToolCall("notifications.reply", mapOf("message" to "hi", "_key" to "k2", "_title" to "Alex Kim")))
        assertEquals(mapOf("message" to "hi"), checked!!.args)
    }

    // 3. A routine carries on after a question.

    @Test
    fun a_routine_runs_the_steps_after_each_yes() {
        val first = ran("run my heading out routine")
        assertEquals("Set to 10. Text Mom: \"leaving now\". Yes or no?", first)
        assertEquals(listOf("10"), light.set)
        assertTrue(runner.waitingForYes)

        assertEquals("Sent to Mom. Set to 30. Call Jordan Park? Yes or no?", ran("yes"))
        assertEquals(listOf("+15550001" to "leaving now"), texts)
        assertEquals(listOf("10", "30"), light.set)
        assertTrue(calls.isEmpty())

        assertEquals("Calling Jordan Park. Set to 50.", ran("yes"))
        assertEquals(listOf("+15550004"), calls)
        assertEquals(listOf("10", "30", "50"), light.set)
        assertFalse(runner.waitingForYes)
    }

    @Test
    fun a_no_skips_only_that_step_of_a_routine() {
        ran("run my heading out routine")
        assertEquals("Okay, I skipped that. Set to 30. Call Jordan Park? Yes or no?", stopped("no"))
        assertTrue(texts.isEmpty())
        assertEquals("Okay, I skipped that. Set to 50.", stopped("no"))
        assertTrue(calls.isEmpty())
        assertEquals(listOf("10", "30", "50"), light.set)
    }

    @Test
    fun a_routine_question_that_lapses_runs_nothing_more() {
        ran("run my heading out routine")
        nowMillis += ToolRunner.CONFIRM_WINDOW_MILLIS + 1
        say("yes")
        assertTrue(texts.isEmpty())
        assertEquals(listOf("10"), light.set)
    }

    @Test
    fun a_missing_routine_says_how_to_make_it() {
        assertEquals(
            "I don't have a routine called i'm home yet. Do the steps one by one, then say: save that as a routine called i'm home.",
            (say("i'm home") as ToolRunner.Outcome.Ran).result.spoken,
        )
    }

    // 4. "go back" is the Back key, not the previous song.

    @Test
    fun go_back_is_the_screen_and_previous_is_the_song() {
        val rules = ToolRules()
        assertEquals("screen.back", rules.match("go back")!!.tool)
        assertEquals("screen.back", rules.match("back")!!.tool)
        for (p in listOf("previous", "previous song", "last track", "go back a song", "go back one track")) {
            assertEquals(p, ToolCall("media.key", mapOf("key" to "previous")), rules.match(p))
        }
    }
}
