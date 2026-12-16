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

    private fun hit(text: String, score: Double) = LaptopRecall.Hit(text, "memory", score, null, 0.35)

    @Test
    fun theSorterPicksNoLookAQuickLookOrADeepLookBeforeAnySearch() {
        for (q in listOf("what's the weather", "call Alysia", "15 percent of 80", "hi", "thanks", "write a plan for a beach day",
            "how do I reset my router", "what is the capital of France", "set a timer for my eggs")) {
            assertEquals(q, LaptopRecall.Look.NONE, LaptopRecall.sort(q))
        }
        for (q in listOf("where's my passport", "what is our wifi password", "who is my dentist", "what do you know about Sam", "do you remember the paint colour")) {
            assertEquals(q, LaptopRecall.Look.QUICK, LaptopRecall.sort(q))
        }
        for (q in listOf("What did I decide about the garage shelves?", "when did I order the brackets", "what do you know about everything I planned for the trip")) {
            assertEquals(q, LaptopRecall.Look.DEEP, LaptopRecall.sort(q))
        }
    }

    @Test
    fun theMatchesCanTurnAQuickLookIntoADeepOne() {
        val q = "what do you know about Sam"
        // Clear, short, well apart: a quick look is enough.
        assertEquals(LaptopRecall.Depth.SHORT, LaptopRecall.depthFor(q, listOf(hit("Sam is the plumber", 0.8), hit("b", 0.6), hit("c", 0.5))))
        // The best match only just counts.
        assertEquals(LaptopRecall.Depth.DEEP, LaptopRecall.depthFor(q, listOf(hit("Sam is the plumber", 0.41))))
        // Three matches too close to tell apart.
        assertEquals(LaptopRecall.Depth.DEEP, LaptopRecall.depthFor(q, listOf(hit("a", 0.8), hit("b", 0.79), hit("c", 0.77))))
        // The quick look would cut the best note off.
        assertEquals(LaptopRecall.Depth.DEEP, LaptopRecall.depthFor(q, listOf(hit("x".repeat(300), 0.8))))
        // A decision or date question.
        assertEquals(LaptopRecall.Depth.DEEP, LaptopRecall.depthFor("when did I order the brackets", listOf(hit("ordered", 0.8))))
        assertEquals(LaptopRecall.Depth.SHORT, LaptopRecall.depthFor(q, emptyList()))
    }

    @Test
    fun theDeepLineShowsMoreButStaysBounded() {
        val many = (1..6).map { hit("x".repeat(900) + it, 1.0 - it / 20.0) }
        val deep = LaptopRecall.line(many, LaptopRecall.Depth.DEEP)!!
        assertTrue(deep.startsWith("You looked further"))
        assertEquals(3, Regex("""\(memory\)""").findAll(deep).count())
        assertTrue(deep.length.toString(), deep.length < 1_350)
        assertTrue(deep.length > LaptopRecall.line(many)!!.length)
    }

    @Test
    fun lookFurtherAndUnsureAnswersAreRecognised() {
        for (t in listOf("look further", "Dig deeper.", "can you look again", "hey geeg, check again", "are you sure?", "keep looking", "have a deeper look")) {
            assertTrue(t, LaptopRecall.askedToLookFurther(t))
        }
        for (t in listOf("look at the weather", "what's the weather", "search for pizza places", "yes")) assertFalse(t, LaptopRecall.askedToLookFurther(t))
        for (a in listOf("I don't have a note about that.", "I'm not sure what you decided.", "I can't find anything on the shelves.")) {
            assertTrue(a, LaptopRecall.soundsUnsure(a))
        }
        assertFalse(LaptopRecall.soundsUnsure("You decided on 40 cm deep shelves."))
    }

    @Test
    fun whatCfgHadGeegForgetIsHiddenFromTheLaptopsCopyButNotErased() = runTest {
        val chats = store()
        chats.add(user("remember that the garage code is 4421"), Channel.CHAT)
        chats.add(geeg("Saved."), Channel.CHAT)
        chats.add(user("what's the weather"), Channel.CHAT)
        val laptop = Laptop()
        val forgotten = Forgotten(java.io.File(dir.root, "forgotten.txt"))
        val sync = ChatSync(chats, forgotten) { laptop.post(it) }
        assertTrue(sync.syncOnce())
        assertFalse(sync.due())

        // cfg forgets the note: a sync is due, and it names the line to hide.
        assertTrue(forgotten.add("the garage code is 4421"))
        assertTrue(sync.due())
        assertTrue(sync.syncOnce())
        assertEquals("[${chats.linesAfter(0, 1).first().id}]", laptop.posts.last().getJSONArray("hide").toString())
        assertFalse(sync.due())
        // The phone's own history still has the line; only what leaves or is searched changes.
        assertEquals(3, chats.linesAfter(0, 10).size)
        assertTrue(forgotten.covers("cfg: remember that the garage code is 4421"))
        assertFalse(forgotten.covers("what's the weather"))
        assertFalse(forgotten.covers("the garage door is open"))
        // Too vague to match on.
        assertFalse(forgotten.add("ok"))
        // Kept across restarts, as hashes: the words themselves are not in the file.
        val file = java.io.File(dir.root, "forgotten.txt")
        assertFalse(file.readText().contains("garage"))
        assertTrue(Forgotten(file).covers("the garage code is 4421"))

        // A line said again later goes out as a placeholder.
        chats.add(user("the garage code is 4421 right?"), Channel.CHAT)
        assertTrue(sync.syncOnce())
        assertEquals(Forgotten.PLACEHOLDER, laptop.got.last().getString("text"))
    }

    @Test
    fun aSureRerankerMeansOneNoteAndAnUnsureOneADeepLook() {
        fun r(text: String, rerank: Double?) = LaptopRecall.Hit(text, "memory", 0.6, null, 0.35, rerank)
        val q = "what do you know about Sam"
        // Top note clearly ahead: one note, in full, even for a decision question.
        val clear = listOf(r("x".repeat(600), 0.93), r("other", 0.2))
        assertEquals(LaptopRecall.Depth.ONE, LaptopRecall.depthFor(q, clear))
        assertEquals(LaptopRecall.Depth.ONE, LaptopRecall.depthFor("what did I decide about the shelves", clear))
        val one = LaptopRecall.line(clear, LaptopRecall.Depth.ONE)!!
        assertEquals(1, Regex("""\(memory\)""").findAll(one).count())
        assertTrue(one.length < 600)
        // Two good notes: both, as before. Nothing sure: look deeper.
        assertEquals(LaptopRecall.Depth.SHORT, LaptopRecall.depthFor(q, listOf(r("a", 0.9), r("b", 0.7))))
        assertEquals(LaptopRecall.Depth.DEEP, LaptopRecall.depthFor(q, listOf(r("a", 0.2), r("b", 0.1))))
        // A second match without a reranker score is "no opinion": both notes go, as before.
        assertEquals(LaptopRecall.Depth.SHORT, LaptopRecall.depthFor(q, listOf(r("a", 0.9), r("b", null))))
        // The score comes in as "rerank"; a raw score outside 0 to 1 is ignored.
        val hits = LaptopRecall.parse("""{"good":0.35,"hits":[{"text":"a","score":0.7,"rerank":0.91},{"text":"b","score":0.6,"rerank":7.2},{"text":"c","score":0.5}]}""")
        assertEquals(listOf(0.91, null, null), hits.map { it.rerank })
    }
}
