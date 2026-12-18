package app.geeg.dot

import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The phone's side of the laptop app's /handoff routes (docs/LAPTOP_APP.md "N30 hand-off"). */
class LaptopJobsTest {

    private val posts = mutableListOf<Pair<String, String>>()
    private val gets = mutableListOf<Pair<String, Int>>()
    private var postReply: Pair<Int, String>? = 201 to
        """{"id":"t12","state":"queued","progress":"queued","worker":null,"text":null,"error":null,"final":false,""" +
        """"triage":{"route":"direct","kind":"LONG_RESEARCH","needs_confirm":false,"est_parts":1}}"""
    private var getReply: Pair<Int, String>? = 200 to
        """{"id":"t12","state":"completed","progress":"completed","worker":"L1","text":"The Aventon Level 2.","error":null,"final":true}"""

    private val laptop = LaptopJobs(
        post = { path, body -> posts += path to body; postReply },
        get = { path, timeoutMs -> gets += path to timeoutMs; getReply },
    )

    private fun body(i: Int = 0) = Json.parseToJsonElement(posts[i].second).jsonObject

    @Test
    fun startingSendsTheTaskAndLetsTheLaptopPickHowToRunIt() = runTest {
        val started = laptop.start("research e-bikes") as LaptopJobs.Started.Ok
        assertEquals("/handoff", posts.single().first)
        assertEquals("research e-bikes", body()["text"]!!.jsonPrimitive.content)
        assertEquals("auto", body()["swarm"]!!.jsonPrimitive.content)
        assertEquals("t12", started.view.id)
        assertEquals("queued", started.view.state)
        assertFalse(started.view.final)
        assertFalse(started.view.needsYes)
        assertEquals("LONG_RESEARCH", started.view.kind)
        assertEquals(false, started.view.swarm)
    }

    @Test
    fun theTaskGoesWithItsOwnPlainBriefAndNothingAboutCfg() = runTest {
        // The laptop adds its own persona (with lines about cfg) unless the request brings a system
        // message; its last privacy check then refuses the task. The brief keeps the job impersonal.
        laptop.start("research e-bikes")
        val messages = body()["messages"]!!.let { it as kotlinx.serialization.json.JsonArray }
        assertEquals(listOf("system", "user"), messages.map { it.jsonObject["role"]!!.jsonPrimitive.content })
        assertEquals(DotPrompt.TASK_BRIEF, messages[0].jsonObject["content"]!!.jsonPrimitive.content)
        assertEquals("research e-bikes", messages[1].jsonObject["content"]!!.jsonPrimitive.content)
        assertFalse(Regex("""\b(cfg|los|geeg)\b""", RegexOption.IGNORE_CASE).containsMatchIn(DotPrompt.TASK_BRIEF))
    }

    @Test
    fun aJobTheLaptopHoldsForAYesSaysSoAndHowItWouldRun() = runTest {
        postReply = 201 to """{"id":"j3","state":"awaiting_approval","progress":"awaiting_approval","text":null,"error":null,"final":false,""" +
            """"triage":{"route":"swarm","kind":"LONG_RESEARCH","needs_confirm":true}}"""
        val view = (laptop.start("research it and email my brother") as LaptopJobs.Started.Ok).view
        assertTrue(view.needsYes)
        assertEquals(true, view.swarm)
    }

    @Test
    fun afterCfgsYesTheTaskGoesAgainAsDecidedWithNoSecondQuestion() = runTest {
        laptop.start("research it and email my brother", swarm = true, kind = "LONG_RESEARCH")
        assertEquals(true, body()["swarm"]!!.jsonPrimitive.boolean)
        assertEquals(false, body()["needs_approval"]!!.jsonPrimitive.boolean)
        assertEquals("LONG_RESEARCH", body()["kind"]!!.jsonPrimitive.content)
    }

    @Test
    fun aLaptopThatCannotBeReachedOrRefusesIsAPlainFailure() = runTest {
        postReply = null
        assertEquals(LaptopJobs.Started.Failed("I can't reach the laptop right now.", unreachable = true), laptop.start("x y z"))
        postReply = 401 to """{"error":"unauthorized"}"""
        assertEquals(LaptopJobs.Started.Failed("The laptop did not accept Geegee's token.", unreachable = false), laptop.start("x y z"))
        postReply = 201 to """{"error":"need text or messages"}"""
        assertEquals(LaptopJobs.Started.Failed("The laptop said: need text or messages.", unreachable = false), laptop.start("x y z"))
        postReply = 503 to "busy"
        assertEquals(LaptopJobs.Started.Failed("The laptop could not take that just now.", unreachable = false), laptop.start("x y z"))
    }

    @Test
    fun lookingAgainWaitsOnlyForAChange() = runTest {
        val seen = laptop.view("t12", since = "queued", waitSeconds = 25) as LaptopJobs.Look.Seen
        assertEquals("/handoff/t12?since=queued&wait=25", gets.single().first)
        // The phone waits a little longer than the laptop holds the request.
        assertTrue(gets.single().second >= 30_000)
        assertTrue(seen.view.final)
        assertEquals("The Aventon Level 2.", seen.view.text)
    }

    @Test
    fun aSwarmJobsProgressIsReadAsWords() = runTest {
        getReply = 200 to """{"id":"j3","state":"running","progress":"2 of 4 parts done","text":null,"error":null,"final":false}"""
        val seen = laptop.view("j3") as LaptopJobs.Look.Seen
        assertEquals("/handoff/j3", gets.single().first)
        assertEquals("2 of 4 parts done", seen.view.progress)
    }

    @Test
    fun aJobTheLaptopForgotIsGoneAndASilentLaptopIsUnreachable() = runTest {
        getReply = 404 to """{"error":"no such hand-off"}"""
        assertEquals(LaptopJobs.Look.Gone, laptop.view("t99"))
        getReply = null
        assertEquals(LaptopJobs.Look.Unreachable, laptop.view("t12"))
        getReply = 200 to "not json"
        assertEquals(LaptopJobs.Look.Unreachable, laptop.view("t12"))
    }

    @Test
    fun cancelAndFeedbackPostToTheJob() = runTest {
        postReply = 200 to """{"ok":true}"""
        assertTrue(laptop.cancel("t12"))
        assertTrue(laptop.feedback("t12", good = false))
        assertEquals(listOf("/handoff/t12/cancel", "/handoff/t12/feedback"), posts.map { it.first })
        assertEquals(false, body(1)["good"]!!.jsonPrimitive.boolean)
        postReply = 409 to """{"error":"nothing finished to rate yet"}"""
        assertFalse(laptop.feedback("t12", good = true))
    }

    @Test
    fun anIdThatIsNotTheLaptopsOwnNeverReachesAUrl() = runTest {
        assertEquals(LaptopJobs.Look.Gone, laptop.view("../pair"))
        assertFalse(laptop.cancel("t12/../../x"))
        assertTrue(gets.isEmpty() && posts.isEmpty())
    }
}
