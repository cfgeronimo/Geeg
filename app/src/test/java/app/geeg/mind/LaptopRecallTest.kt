package app.geeg.mind

import app.geeg.conversation.Channel
import app.geeg.conversation.ConversationStore
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.test.runTest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.junit.rules.TemporaryFolder

/** Finish plan step 7.7: old chats go to the laptop, and memory questions ask its search first. */
// org.json is a stub in plain unit tests; Robolectric gives the real one (as in MemorySyncTest).
@RunWith(RobolectricTestRunner::class)
class LaptopRecallTest {
    @get:Rule
    val dir = TemporaryFolder()

    private fun store() = ConversationStore(java.io.File(dir.root, "conversation.jsonl")) { 1_000L }
    private fun user(t: String) = ChatMessage(ChatMessage.Role.USER, t)
    private fun geeg(t: String) = ChatMessage(ChatMessage.Role.ASSISTANT, t)

    /** A laptop that keeps what it is sent. */
    private class Laptop(var have: Long = 0, var up: Boolean = true) {
        val got = ArrayList<JSONObject>()
        val posts = ArrayList<JSONObject>()
        fun post(body: String): MemorySync.Reply? {
            if (!up) return null
            val o = JSONObject(body)
            posts += o
            val lines = o.getJSONArray("lines")
            for (i in 0 until lines.length()) lines.getJSONObject(i).let { got += it; have = maxOf(have, it.getLong("id")) }
            return MemorySync.Reply(200, """{"have":$have}""")
        }
    }

    @Test
    fun everyChatIncludingOlderOnesIsSentOnceThenOnlyNewLines() = runTest {
        val chats = store()
        chats.add(user("garage shelves should be 40 cm deep"), Channel.CHAT)
        chats.add(geeg("Noted."), Channel.CHAT)
        chats.newConversation()
        chats.add(user("call test"), Channel.CALL)
        val laptop = Laptop()
        val sync = ChatSync(chats) { laptop.post(it) }

        assertTrue(sync.due())
        assertTrue(sync.syncOnce())
        assertEquals(listOf(1L, 2L, 3L), laptop.got.map { it.getLong("id") })
        assertEquals(listOf(0L, 0L, 1L), laptop.got.map { it.getLong("c") })
        assertEquals("USER", laptop.got[0].getString("role"))
        assertEquals("CALL", laptop.got[2].getString("via"))
        assertEquals(1_000L, laptop.got[0].getLong("at"))
        // The history number is the first line's time, so a cleared and restarted history shows.
        assertTrue(laptop.posts.all { it.getLong("history") == 1_000L })
        assertFalse(sync.due())

        chats.add(geeg("Hello."), Channel.CALL)
        assertTrue(sync.due())
        assertTrue(sync.syncOnce())
        assertEquals(listOf(1L, 2L, 3L, 4L), laptop.got.map { it.getLong("id") })
    }

    @Test
    fun aLaptopThatAlreadyHoldsLinesIsOnlySentTheRest() = runTest {
        val chats = store()
        repeat(5) { chats.add(user("line $it"), Channel.CHAT) }
        val laptop = Laptop(have = 3)
        assertTrue(ChatSync(chats) { laptop.post(it) }.syncOnce())
        assertEquals(listOf(4L, 5L), laptop.got.map { it.getLong("id") })
    }

    @Test
    fun longHistoriesGoInPagesMarkedMore() = runTest {
        val chats = store()
        repeat(ChatSync.PAGE + 5) { chats.add(user("line $it"), Channel.CHAT) }
        val laptop = Laptop()
        assertTrue(ChatSync(chats) { laptop.post(it) }.syncOnce())
        assertEquals(ChatSync.PAGE + 5, laptop.got.size)
        val pages = laptop.posts.filter { it.getJSONArray("lines").length() > 0 }
        assertEquals(listOf(true, false), pages.map { it.getBoolean("more") })
    }

    @Test
    fun aLaptopThatIsAwayIsTriedAgainLater() = runTest {
        val chats = store()
        chats.add(user("hello"), Channel.CHAT)
        val laptop = Laptop(up = false)
        val sync = ChatSync(chats) { laptop.post(it) }
        assertFalse(sync.syncOnce())
        assertTrue(sync.due())
        laptop.up = true
        assertTrue(sync.syncOnce())
        assertEquals(1, laptop.got.size)
    }

    @Test
    fun onlyRealMatchesAreKeptBestFirst() {
        val hits = LaptopRecall.parse(
            """{"good":0.4,"hits":[
                {"text":"cfg: shelves 40 cm deep\nassistant: Noted.","source":"chat","at":1,"score":0.62,"title":"Garage"},
                {"text":"weak","source":"memory","at":null,"score":0.39},
                {"text":"the garage code is 4421","source":"memory","at":2,"score":0.9,"title":null},
                {"text":"","source":"memory","score":0.99}]}""",
        )
        assertEquals(listOf("the garage code is 4421", "cfg: shelves 40 cm deep\nassistant: Noted."), hits.map { it.text })
        assertNull(hits[0].title)
        assertEquals(
            "From cfg's saved memory and past chats (answer from these; say so if they don't cover it): " +
                "(memory) the garage code is 4421 | (past chat \"Garage\") cfg: shelves 40 cm deep assistant: Noted.",
            LaptopRecall.line(hits),
        )
        assertNull(LaptopRecall.line(emptyList()))
        // Only the best two, each cut to 200 characters, so the phone model has little to read.
        val many = (1..5).map { LaptopRecall.Hit("x".repeat(500) + it, "memory", 1.0 - it / 10.0, null) }
        val line = LaptopRecall.line(many)!!
        assertEquals(2, Regex("""\(memory\)""").findAll(line).count())
        assertTrue(line.length < 520)
        // Without a "good" value the phone's own bar of 0.35 applies.
        assertEquals(1, LaptopRecall.parse("""{"hits":[{"text":"a","score":0.36},{"text":"b","score":0.34}]}""").size)
    }

    @Test
    fun aFailedOrOddAnswerGivesNoHits() = runTest {
        assertTrue(LaptopRecall { null }.search("what did i decide about the shelves").isEmpty())
        assertTrue(LaptopRecall { MemorySync.Reply(500, "boom") }.search("x").isEmpty())
        assertTrue(LaptopRecall { MemorySync.Reply(200, "not json") }.search("x").isEmpty())
    }

    @Test
    fun memoryQuestionsAreRecognisedAndOrdinaryOnesAreNot() {
        for (q in listOf(
            "What did I decide about the garage shelves?", "what do you know about Sam", "Do you remember the paint colour",
            "hey geeg, what did we say about the trip", "when did I order the brackets", "did I ever mention a dentist",
        )) assertTrue(q, LaptopRecall.isMemoryQuestion(q))
        for (q in listOf("what's the weather", "write a plan for a beach day", "remember that the code is 4421", "what time is it")) {
            assertFalse(q, LaptopRecall.isMemoryQuestion(q))
        }
    }
}
