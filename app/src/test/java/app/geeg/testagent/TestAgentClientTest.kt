package app.geeg.testagent

import app.geeg.testagent.TestAgentClient.Event
import app.geeg.ui.testagent.AgentLine
import app.geeg.ui.testagent.TestAgentViewModel
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class TestAgentClientTest {
    private val posted = mutableListOf<Pair<String, String>>()

    /** The laptop's stream for one answer, exactly as web_testagent writes it. */
    private val streamLines = listOf(
        "event: thinking", "data: {\"text\": \"hmm\"}", "",
        "event: tool", "data: {\"id\": \"t1\", \"name\": \"run_batch\", \"label\": \"Run a batch\"}", "",
        "event: tool_done", "data: {\"id\": \"t1\", \"ok\": true, \"summary\": \"3 passed\"}", "",
        "event: text", "data: {\"text\": \"All \"}", "",
        "event: text", "data: {\"text\": \"green.\"}", "",
        "event: approval", "data: {\"id\": \"a0001\", \"kind\": \"bank_add\", \"what\": \"add 3 cases\", \"why\": \"new failures\", \"status\": \"open\"}", "",
        "event: done", "data: {\"model\": \"m\", \"label\": \"Claude Haiku\", \"cost_usd\": 0.0123}", "",
    )

    private fun client(postReply: Pair<Int, String>? = 200 to "{\"id\": 7, \"title\": \"\"}", streamCode: Int? = 200) = TestAgentClient(
        post = { path, body -> posted += path to body; postReply },
        stream = { path, body, onLine -> posted += path to body; if (streamCode == 200) streamLines.forEach(onLine); streamCode },
    )

    @Test
    fun aWholeAnswerBecomesEventsInOrder() = runTest {
        val events = mutableListOf<Event>()
        val c = client()
        val id = c.newChat()
        assertEquals(7L, id)
        c.send(id!!, "run the smoke set") { events += it }
        assertEquals("/testagent/conversations/7/send", posted.last().first)
        assertTrue(posted.last().second.contains("\"model\":\"auto\""))
        assertEquals(
            listOf(
                Event.Tool("t1", "Run a batch"),
                Event.ToolDone("t1", true, "3 passed"),
                Event.Text("All "),
                Event.Text("green."),
                Event.Approval(TestAgentClient.Card("a0001", "Bank add", "add 3 cases", "new failures", "open", "")),
                Event.Done("Claude Haiku", 0.0123),
            ),
            events,
        )
    }

    @Test
    fun theChatLinesJoinTextAndMarkSteps() {
        var lines = listOf<AgentLine>(AgentLine.You("hi"))
        for (e in listOf(Event.Tool("t1", "Run"), Event.Text("A"), Event.Text("B"), Event.ToolDone("t1", false, "no phones"))) {
            lines = TestAgentViewModel.apply(lines, e)
        }
        assertEquals(AgentLine.Step("t1", "Run", done = true, ok = false, summary = "no phones"), lines[1])
        assertEquals(AgentLine.Agent("AB"), lines[2])
    }

    @Test
    fun noLaptopOrNoEntryIsSaidPlainly() = runTest {
        val errors = mutableListOf<String>()
        assertNull(client(postReply = null).newChat { errors += it })
        assertNull(client(postReply = 401 to "{}").newChat { errors += it })
        assertEquals(listOf(TestAgentClient.NOT_REACHED, TestAgentClient.NO_ENTRY), errors)
        val events = mutableListOf<Event>()
        client(streamCode = null).send(1, "x") { events += it }
        assertEquals(listOf<Event>(Event.Error(TestAgentClient.NOT_REACHED)), events)
    }

    @Test
    fun anApprovalTapSendsYesOrNo() = runTest {
        val c = client(postReply = 200 to "{\"id\": \"a0001\", \"kind\": \"bank_add\", \"what\": \"w\", \"status\": \"yes\", \"result\": \"added\"}")
        val card = c.answer("a0001", yes = true)
        assertEquals("/testagent/approvals/a0001" to "{\"answer\":\"yes\"}", posted.last())
        assertEquals("yes", card?.status)
        assertEquals(false, card?.open)
    }

    @Test
    fun sseParserHandlesCarriageReturnsAndAMissingLastBlankLine() {
        val got = mutableListOf<Pair<String, String>>()
        val p = SseParser { n, d -> got += n to d }
        listOf("event: text\r", "data: {\"text\":\"a\"}\r", "\r", ": keep-alive", "event: done", "data: {}").forEach(p::line)
        p.end()
        assertEquals(listOf("text" to "{\"text\":\"a\"}", "done" to "{}"), got)
    }
}
