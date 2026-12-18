package app.geeg.dot

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The conductor: starts the laptop on work, watches it, reports back and learns (COMMANDS.md section 21). */
@OptIn(ExperimentalCoroutinesApi::class)
class DotConductorTest {

    private val posts = mutableListOf<Pair<String, String>>()
    private val gets = mutableListOf<String>()

    /** One reply per request, in order; the last one repeats. */
    private val postReplies = ArrayDeque<Pair<Int, String>?>()
    private val getReplies = ArrayDeque<Pair<Int, String>?>()
    private var clock = 1_000_000L
    private var linked = true
    private val store = DotJobStore(null)
    private val memory = DelegationMemory(null)

    private val direct = """{"route":"direct","kind":"LONG_RESEARCH","needs_confirm":false}"""
    private val swarmNeedsYes = """{"route":"swarm","kind":"LONG_RESEARCH","needs_confirm":true}"""

    private fun queued(id: String, state: String = "queued", triage: String = direct): Pair<Int, String> =
        201 to """{"id":"$id","state":"$state","progress":"$state","text":null,"error":null,"final":false,"triage":$triage}"""

    private fun running(id: String): Pair<Int, String> =
        200 to """{"id":"$id","state":"running","progress":"running","text":null,"error":null,"final":false}"""

    private fun finished(id: String, text: String): Pair<Int, String> =
        200 to """{"id":"$id","state":"completed","progress":"completed","text":"$text","error":null,"final":true}"""

    private val ok: Pair<Int, String> = 200 to """{"ok":true}"""

    private fun <T> ArrayDeque<T>.next(): T? = if (size > 1) removeFirst() else firstOrNull()

    private fun conductor(scope: CoroutineScope) = DotConductor(
        laptop = LaptopJobs(
            post = { path, body -> posts += path to body; postReplies.next() },
            get = { path, _ -> gets += path; getReplies.next() },
        ),
        store = store,
        scope = scope,
        linked = { linked },
        learned = memory,
        now = { clock },
    )

    private fun body(i: Int) = Json.parseToJsonElement(posts[i].second).jsonObject

    private fun TestScope.settle(ms: Long = 60_000) {
        advanceTimeBy(ms)
        runCurrent()
    }

    @Test
    fun aTaskIsStartedAcknowledgedAndShownAsWorking() = runTest {
        postReplies += queued("t12")
        getReplies += running("t12")
        val turn = conductor(backgroundScope).delegate("research the best e-bikes under 2000 dollars")

        assertTrue(turn.toString(), turn is Turn.Said && turn.text in Conductor.ACKS)
        val job = store.jobs.value.single()
        assertEquals("t12", job.id)
        assertEquals(DotJob.State.WORKING, job.state)
        assertEquals("research the best e-bikes under 2000 dollars", job.task)
        assertEquals("LONG_RESEARCH", job.kind)
        assertEquals("/handoff", posts.single().first)
    }

    @Test
    fun smallTalkStartsNothing() = runTest {
        assertEquals(Turn.Pass, conductor(backgroundScope).delegate("how's your day going"))
        assertTrue(posts.isEmpty() && store.jobs.value.isEmpty())
    }

    @Test
    fun whenTheLaptopFinishesTheResultIsKeptAndAnnouncedOnce() = runTest {
        postReplies += queued("t12")
        getReplies += listOf(running("t12"), finished("t12", "The Aventon Level 2."))
        val c = conductor(backgroundScope)
        val announced = mutableListOf<DotJob>()
        backgroundScope.launch { c.finished.collect { announced += it } }
        runCurrent()

        c.delegate("research the best e-bikes under 2000 dollars")
        settle()

        assertEquals(listOf("/handoff/t12?since=queued&wait=25", "/handoff/t12?since=running&wait=25"), gets)
        val job = store.get("t12")!!
        assertEquals(DotJob.State.DONE, job.state)
        assertEquals("The Aventon Level 2.", job.text)
        assertEquals(false, job.told)
        assertEquals(listOf(job), announced)
    }

    @Test
    fun aLaptopThatGoesQuietIsAskedAgainAndTheJobIsNotLost() = runTest {
        postReplies += queued("t12")
        getReplies += listOf(null, null, finished("t12", "Still got it."))
        conductor(backgroundScope).delegate("research the best e-bikes under 2000 dollars")
        settle()
        assertEquals(DotJob.State.DONE, store.get("t12")!!.state)
        assertEquals(3, gets.size)
    }

    @Test
    fun aJobTheLaptopNoLongerHasIsMarkedFailed() = runTest {
        postReplies += queued("t12")
        getReplies += (404 to """{"error":"no such hand-off"}""")
        val c = conductor(backgroundScope)
        val announced = mutableListOf<DotJob>()
        backgroundScope.launch { c.finished.collect { announced += it } }
        runCurrent()
        c.delegate("research the best e-bikes under 2000 dollars")
        settle()
        assertEquals(DotJob.State.FAILED, store.get("t12")!!.state)
        assertEquals("the laptop no longer has that job", store.get("t12")!!.error)
        assertEquals(1, announced.size)
    }

    @Test
    fun aJobThatWouldSendOrDeleteWaitsForCfgsYesAndThenGoesThrough() = runTest {
        postReplies += listOf(queued("t12", "awaiting_approval", swarmNeedsYes), ok, queued("j13"))
        getReplies += running("j13")
        val c = conductor(backgroundScope)

        val asked = c.delegate("research flights and email my brother the summary")
        assertTrue(asked.toString(), asked is Turn.Said && asked.text.endsWith("Should I go ahead?"))
        assertEquals(DotJob.State.WAITING_FOR_YES, store.jobs.value.single().state)
        assertTrue(gets.isEmpty())

        val yes = c.command("yes")
        assertTrue(yes.toString(), yes is Turn.Said)
        assertEquals(listOf("/handoff", "/handoff/t12/cancel", "/handoff"), posts.map { it.first })
        assertEquals(true, body(2)["swarm"]!!.jsonPrimitive.boolean)
        assertEquals(false, body(2)["needs_approval"]!!.jsonPrimitive.boolean)
        val job = store.jobs.value.single()
        assertEquals("j13", job.id)
        assertEquals(DotJob.State.WORKING, job.state)
    }

    @Test
    fun aNoDropsTheWaitingJob() = runTest {
        postReplies += listOf(queued("t12", "awaiting_approval", swarmNeedsYes), ok)
        val c = conductor(backgroundScope)
        c.delegate("research flights and email my brother the summary")

        assertEquals(Turn.Said("Okay, I dropped it."), c.command("no"))
        assertEquals("/handoff/t12/cancel", posts.last().first)
        assertEquals(DotJob.State.CANCELLED, store.get("t12")!!.state)
    }

    @Test
    fun aLateYesIsNotAnAnswerButTheCardStillWorks() = runTest {
        postReplies += listOf(queued("t12", "awaiting_approval", swarmNeedsYes), ok, queued("t13"))
        getReplies += running("t13")
        val c = conductor(backgroundScope)
        c.delegate("research flights and email my brother the summary")

        clock += 61_000
        assertEquals(Turn.Pass, c.command("yes"))
        assertEquals(DotJob.State.WAITING_FOR_YES, store.get("t12")!!.state)

        c.approve("t12")
        assertEquals(DotJob.State.WORKING, store.jobs.value.single().state)
    }

    @Test
    fun statusIsAnsweredFromThePhonesOwnList() = runTest {
        postReplies += queued("t12")
        getReplies += running("t12")
        val c = conductor(backgroundScope)
        c.delegate("research the best e-bikes under 2000 dollars")
        clock += 180_000

        assertEquals(Turn.Said(Conductor.status(store.jobs.value, clock)), c.command("what are you working on"))
        assertEquals(1, posts.size)
        assertEquals(Turn.Pass, c.command("tell me a joke"))
    }

    @Test
    fun cancelThatStopsTheNewestOpenJobAndEverythingStopsAll() = runTest {
        postReplies += listOf(queued("t12"), queued("t13"), ok)
        getReplies += running("t12")
        val c = conductor(backgroundScope)
        c.delegate("research the best e-bikes under 2000 dollars")
        clock += 1_000
        c.delegate("compare the Pixel 9 and the iPhone 16")

        val one = c.command("cancel that")
        assertTrue(one.toString(), one is Turn.Said)
        assertEquals("/handoff/t13/cancel", posts.last().first)
        assertEquals(DotJob.State.CANCELLED, store.get("t13")!!.state)
        assertEquals(DotJob.State.WORKING, store.get("t12")!!.state)

        c.command("cancel everything")
        assertEquals(DotJob.State.CANCELLED, store.get("t12")!!.state)
    }

    @Test
    fun askingForTheResultReadsItAndMarksItHeard() = runTest {
        postReplies += queued("t12")
        getReplies += finished("t12", "The Aventon Level 2.")
        val c = conductor(backgroundScope)
        c.delegate("research the best e-bikes under 2000 dollars")
        settle()

        val read = c.command("what did you find")
        assertEquals(Turn.Said(Conductor.done(store.get("t12")!!.copy(told = false))), read)
        assertTrue(store.get("t12")!!.told)
    }

    @Test
    fun askingForAResultThatIsNotBackYetSaysSo() = runTest {
        postReplies += queued("t12")
        getReplies += running("t12")
        val c = conductor(backgroundScope)
        c.delegate("research the best e-bikes under 2000 dollars")
        val read = c.command("what did you find")
        assertTrue(read.toString(), read is Turn.Said && read.text.startsWith("It's not back yet."))
    }

    @Test
    fun praiseRightAfterAResultGoesToTheLaptopAsFeedback() = runTest {
        postReplies += listOf(queued("t12"), ok)
        getReplies += finished("t12", "The Aventon Level 2.")
        val c = conductor(backgroundScope)
        c.delegate("research the best e-bikes under 2000 dollars")
        settle()
        c.told("t12")

        assertTrue(c.command("that was great") is Turn.Said)
        assertEquals("/handoff/t12/feedback", posts.last().first)
        assertEquals(true, body(1)["good"]!!.jsonPrimitive.boolean)
        assertEquals(true, store.get("t12")!!.rated)

        clock += 300_000
        assertEquals(Turn.Pass, c.command("that was great"))
    }

    @Test
    fun doThatOnTheLaptopSendsThePreviousRequestAndIsRemembered() = runTest {
        postReplies += listOf(queued("t12"), queued("t13"))
        getReplies += running("t12")
        val c = conductor(backgroundScope)
        assertEquals(Turn.Pass, c.delegate("explain how tides work"))

        val turn = c.command("do that on the laptop", previous = "explain how tides work")
        assertTrue(turn.toString(), turn is Turn.Said)
        assertEquals("explain how tides work", body(0)["text"]!!.jsonPrimitive.content)
        assertEquals(true, memory.prefers("explain how black holes form"))

        // From now on that kind of request goes to the laptop by itself.
        assertTrue(c.delegate("explain how black holes form") is Turn.Said)
        assertEquals(2, store.jobs.value.size)
    }

    @Test
    fun doThatOnTheLaptopWithNothingBeforeItAsksWhat() = runTest {
        val turn = conductor(backgroundScope).command("do that on the laptop", previous = null)
        assertEquals(Turn.Said("Do what on the laptop? Tell me the job."), turn)
        assertTrue(posts.isEmpty())
    }

    @Test
    fun justAnswerTakesTheJobBackAndIsRemembered() = runTest {
        postReplies += listOf(queued("t12"), ok)
        getReplies += running("t12")
        val c = conductor(backgroundScope)
        c.delegate("plan my Saturday in Portland")

        val turn = c.command("no, just answer it")
        assertTrue(turn.toString(), turn is Turn.Lead)
        assertEquals("/handoff/t12/cancel", posts.last().first)
        assertEquals(DotJob.State.CANCELLED, store.get("t12")!!.state)
        assertEquals(false, memory.prefers("plan my week"))
        assertEquals(Turn.Pass, c.delegate("plan my Sunday in Seattle"))
    }

    @Test
    fun onItsOwnGeegeeJustAnswersAndOnlyMentionsTheLaptopWhenCfgNamedIt() = runTest {
        // Standalone: no laptop is linked. Work is not handed off and nothing is said about a laptop.
        val c = conductor(backgroundScope)
        linked = false
        // The phone does it itself, now: the model is told to give the result in this reply.
        assertEquals(Turn.Own("research the best e-bikes under 2000 dollars"), c.delegate("research the best e-bikes under 2000 dollars"))

        val named = c.delegate("have the laptop research the best e-bikes under 2000 dollars")
        assertTrue(named.toString(), named is Turn.Lead && "laptop isn't linked" in named.text && named.doNow == "research the best e-bikes under 2000 dollars")

        val redo = c.command("do that on the laptop", previous = "explain how tides work")
        assertTrue(redo.toString(), redo is Turn.Said && "laptop isn't linked" in redo.text)
        // Nothing is learned from a correction that could not be carried out.
        assertNull(memory.prefers("explain how black holes form"))
        assertTrue(posts.isEmpty() && store.jobs.value.isEmpty())
    }

    @Test
    fun aLinkedLaptopThatDoesNotAnswerIsSaidOnceAndGeegeeAnswersItself() = runTest {
        val c = conductor(backgroundScope)
        postReplies += null as Pair<Int, String>?
        val silent = c.delegate("research the best e-bikes under 2000 dollars")
        assertTrue(silent.toString(), silent is Turn.Lead && "laptop" in silent.text && silent.doNow == "research the best e-bikes under 2000 dollars")
        assertTrue(store.jobs.value.isEmpty())
    }

    @Test
    fun openJobsAreWatchedAgainAfterARestart() = runTest {
        store.put(DotJob("t12", "research the best e-bikes", DotJob.State.WORKING, laptopState = "running", startedAt = clock))
        getReplies += finished("t12", "The Aventon Level 2.")
        val c = conductor(backgroundScope)
        val announced = mutableListOf<DotJob>()
        backgroundScope.launch { c.finished.collect { announced += it } }
        runCurrent()

        c.resume()
        settle()

        assertEquals(DotJob.State.DONE, store.get("t12")!!.state)
        assertEquals(1, announced.size)
        assertEquals("/handoff/t12?since=running&wait=25", gets.single())
    }

    @Test
    fun aJobIsNeverWatchedTwice() = runTest {
        store.put(DotJob("t12", "research the best e-bikes", DotJob.State.WORKING, laptopState = "running", startedAt = clock))
        getReplies += finished("t12", "Once.")
        val c = conductor(backgroundScope)
        c.resume()
        c.resume()
        settle()
        assertEquals(1, gets.size)
    }

    @Test
    fun ratingFromTheScreenWorksWithoutWords() = runTest {
        store.put(DotJob("t12", "research the best e-bikes", DotJob.State.DONE, text = "x", startedAt = clock))
        postReplies += ok
        val c = conductor(backgroundScope)
        c.rate("t12", good = false)
        assertEquals("/handoff/t12/feedback", posts.single().first)
        assertEquals(false, store.get("t12")!!.rated)
        assertNull(store.get("t99"))
    }

    @Test
    fun theBrainSwapAnswersInTheTurnAndWithoutOneTheTurnGoesOn() = runTest {
        val asked = mutableListOf<String>()
        val swap = object : BrainSwap {
            override suspend fun next(): String? = "Now on Groq.".also { asked += "next" }
            override suspend fun nextModel(): String? = "Now on Groq, model qwen/qwen3.8-27b."
            override suspend fun use(name: String): String? = if (name == "gemini") "Okay, larger jobs go to Google now." else null
            override suspend fun which(): String? = "It's on automatic."
        }
        val c = DotConductor(
            laptop = LaptopJobs(post = { _, _ -> null }, get = { _, _ -> null }),
            store = store, scope = backgroundScope, brains = swap,
        )
        assertEquals(Turn.Said("Now on Groq."), c.command("next brain"))
        assertEquals(Turn.Said("Now on Groq, model qwen/qwen3.8-27b."), c.command("next model"))
        assertEquals(Turn.Said("Okay, larger jobs go to Google now."), c.command("use gemini as your brain"))
        assertEquals(Turn.Said("It's on automatic."), c.command("which brain are you using"))
        // A name that is no service is not the conductor's to answer: the model gets the turn.
        assertEquals(Turn.Pass, c.command("use the laptop as your brain"))
        // Where there is no such choice (the Geeg app), nothing changes.
        assertEquals(Turn.Pass, conductor(backgroundScope).command("next brain"))
        assertEquals(listOf("next"), asked)
    }
}
