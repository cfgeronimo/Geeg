package app.geeg.dot

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * On its own (no laptop) Geegee does the larger jobs itself, in the background, with the same
 * talk around them as a laptop job: an acknowledgement, a status, a result, a cancel.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PhoneJobsTest {

    private val store = DotJobStore(null)
    private var clock = 1_000_000L
    private var ready = true
    private val opened = mutableListOf<String>()

    /** The worker: each job waits here until the test lets it finish. */
    private val ending = CompletableDeferred<PhoneWork.Result?>()
    private var progress: ((String) -> Unit)? = null
    private var worked = mutableListOf<String>()

    /** A question the worker puts to cfg while it works (a tap that pays), and what he answered. */
    private var question: String? = null
    private var answered: Boolean? = null
    private val worker = object : PhoneWork {
        override suspend fun ready() = ready
        override suspend fun takes(said: String) = said.startsWith("open chrome and")
        override suspend fun run(task: String, progress: (String) -> Unit, ask: suspend (String) -> Boolean): PhoneWork.Result? {
            worked += task
            this@PhoneJobsTest.progress = progress
            question?.let { answered = ask(it) }
            return ending.await()
        }
    }

    private fun conductor(scope: CoroutineScope) = DotConductor(
        laptop = LaptopJobs(post = { _, _ -> null }, get = { _, _ -> null }),
        store = store,
        scope = scope,
        linked = { false },
        now = { clock },
        phone = worker,
        open = { url -> opened += url; true },
    )

    private val result = PhoneWork.Result(
        text = "The Moto G Power is the pick: 8 GB of memory for 199 dollars.",
        spoken = "Get the Moto G Power. It has the most memory for the money.",
        link = "https://shop.example.com/moto-g-power",
        by = "kimi",
    )

    @Test
    fun aLargerJobIsTakenOnAcknowledgedAndDoneInTheBackground() = runTest {
        val c = conductor(backgroundScope)
        val turn = c.delegate("research the best budget phone for my swarm")
        runCurrent()

        assertTrue(turn.toString(), turn is Turn.Said && turn.text in Conductor.PHONE_ACKS)
        val job = store.jobs.value.single()
        assertTrue(job.id.startsWith("p"))
        assertEquals(DotJob.State.WORKING, job.state)
        assertEquals(listOf("research the best budget phone for my swarm"), worked)

        progress!!("Reading 4 pages")
        assertEquals("Reading 4 pages", store.jobs.value.single().progress)
        assertTrue(Conductor.status(store.jobs.value, clock).contains("So far: Reading 4 pages."))

        ending.complete(result)
        runCurrent()
        val done = store.jobs.value.single()
        assertEquals(DotJob.State.DONE, done.state)
        assertEquals(result.text, done.text)
        assertEquals(result.link, done.link)
        // Said short: the worker's own two sentences, not the first lines of the write-up.
        assertEquals("Done: research the best budget phone for my swarm. Get the Moto G Power. It has the most memory for the money. The rest is on screen.", Conductor.done(done))
    }

    @Test
    fun takingAJobOnItselfItNeverSaysTheLaptopHasIt() = runTest {
        val c = conductor(backgroundScope)
        val said = (1..6).map { i -> clock += 1_000; (c.delegate("research the best budget phone number $i for me") as Turn.Said).text }
        assertTrue(said.toString(), said.none { it.contains("laptop", ignoreCase = true) })
        assertTrue(said.toSet().size > 1)
    }

    @Test
    fun withoutABrainForItThePhonesModelAnswersInTheSameTurnAsBefore() = runTest {
        ready = false
        val turn = conductor(backgroundScope).delegate("research the best budget phone for my swarm")
        assertEquals(Turn.Own("research the best budget phone for my swarm"), turn)
        assertTrue(store.jobs.value.isEmpty())
    }

    @Test
    fun aJobThatCouldNotBeDoneSaysSo() = runTest {
        val c = conductor(backgroundScope)
        c.delegate("research the best budget phone for my swarm")
        runCurrent()
        ending.complete(null)
        runCurrent()
        val job = store.jobs.value.single()
        assertEquals(DotJob.State.FAILED, job.state)
        assertTrue(Conductor.done(job).startsWith("That didn't work:"))
    }

    @Test
    fun cancelStopsTheWorkOnThePhone() = runTest {
        val c = conductor(backgroundScope)
        c.delegate("research the best budget phone for my swarm")
        runCurrent()
        val said = (c.command("cancel that") as Turn.Said).text
        runCurrent()
        assertTrue(said.startsWith("Okay, I stopped"))
        assertEquals(DotJob.State.CANCELLED, store.jobs.value.single().state)
        // A result that arrives after the cancel changes nothing.
        ending.complete(result)
        runCurrent()
        assertEquals(DotJob.State.CANCELLED, store.jobs.value.single().state)
    }

    @Test
    fun aPhoneJobLeftRunningWhenTheAppClosedIsNotLeftHanging() = runTest {
        store.put(DotJob(id = "p7", task = "research phones", state = DotJob.State.WORKING, startedAt = clock))
        conductor(backgroundScope).resume()
        runCurrent()
        val job = store.jobs.value.single()
        assertEquals(DotJob.State.FAILED, job.state)
        assertEquals("the app was closed before I finished", job.error)
    }

    private suspend fun finishedJob(c: DotConductor, scope: kotlinx.coroutines.test.TestScope) {
        c.delegate("research the best budget phone for my swarm")
        scope.runCurrent()
        ending.complete(result)
        scope.runCurrent()
        c.told(store.jobs.value.single().id)
    }

    @Test
    fun openItOpensThePageTheResultPointsTo() = runTest {
        val c = conductor(backgroundScope)
        finishedJob(c, this)
        assertEquals(Turn.Said("Opening it."), c.command("open it"))
        assertEquals(Turn.Said("Opening it."), c.command("pull up that link for me"))
        assertEquals(listOf(result.link, result.link), opened)
    }

    @Test
    fun askedWhatItFoundItSaysTheShortVersionFirstAndMoreOnlyWhenAskedAgain() = runTest {
        // N30, Dec 18: the result had been seen on screen, and "what did you find" read 45 seconds of it.
        val c = conductor(backgroundScope)
        finishedJob(c, this)
        val first = (c.command("what did you find") as Turn.Said).text
        assertEquals("Done: research the best budget phone for my swarm. Get the Moto G Power. It has the most memory for the money. The rest is on screen.", first)
        val again = (c.command("give me the rest") as Turn.Said).text
        assertEquals("The Moto G Power is the pick: 8 GB of memory for 199 dollars.", again)
    }

    @Test
    fun aResultSaidAloudWhenItCameBackIsNotSaidShortAgain() = runTest {
        val c = conductor(backgroundScope)
        c.delegate("research the best budget phone for my swarm")
        runCurrent()
        ending.complete(result)
        runCurrent()
        c.told(store.jobs.value.single().id, aloud = true)
        assertEquals("The Moto G Power is the pick: 8 GB of memory for 199 dollars.", (c.command("what did you find") as Turn.Said).text)
    }

    @Test
    fun aTaskInsideAnAppIsAJobWhenTheWorkerTakesIt() = runTest {
        // "open chrome and search for cheap phones" is no job by the conductor's own rules; the worker knows the apps.
        val c = conductor(backgroundScope)
        val turn = c.delegate("open chrome and search for cheap phones")
        runCurrent()
        assertTrue(turn is Turn.Said && turn.text in Conductor.PHONE_ACKS)
        assertEquals(listOf("open chrome and search for cheap phones"), worked)
        // Not without a brain for it.
        ready = false
        assertEquals(Turn.Pass, conductor(backgroundScope).delegate("open chrome and search for cheap phones"))
    }

    @Test
    fun aQuestionFromTheWorkerHoldsTheJobUntilCfgSaysYes() = runTest {
        question = "Tap \"Place order\" in Chrome?"
        val c = conductor(backgroundScope)
        val asks = mutableListOf<DotJob>()
        backgroundScope.launch { c.asking.collect { asks += it } }
        c.delegate("open chrome and search for cheap phones")
        runCurrent()

        val held = store.jobs.value.single()
        assertEquals(DotJob.State.WAITING_FOR_YES, held.state)
        assertEquals("Tap \"Place order\" in Chrome?", held.ask)
        assertEquals(listOf(held.id), asks.map { it.id })
        assertEquals(null, answered)

        assertEquals(Turn.Said("Okay, going on."), c.command("yes"))
        runCurrent()
        assertEquals(true, answered)
        assertEquals(DotJob.State.WORKING, store.jobs.value.single().state)
        assertEquals(null, store.jobs.value.single().ask)
    }

    @Test
    fun aNoOrSilenceLeavesTheThingUndone() = runTest {
        question = "Tap \"Place order\" in Chrome?"
        val c = conductor(backgroundScope)
        c.delegate("open chrome and search for cheap phones")
        runCurrent()
        assertEquals(Turn.Said("Okay, I won't."), c.command("no"))
        runCurrent()
        assertEquals(false, answered)

        // Silence: after five minutes the answer is no.
        answered = null
        val quiet = conductor(backgroundScope)
        quiet.delegate("open chrome and search for cheap phones again")
        runCurrent()
        advanceTimeBy(5 * 60_000 + 1_000)
        runCurrent()
        assertEquals(false, answered)
    }

    @Test
    fun withNoLinkToOpenThoseWordsAreLeftToTheTools() = runTest {
        assertEquals(Turn.Pass, conductor(backgroundScope).command("open it"))
        assertTrue(opened.isEmpty())
    }

    @Test
    fun buyingAsksFirstAndOnlyOpensThePageOnAYes() = runTest {
        val c = conductor(backgroundScope)
        finishedJob(c, this)
        val asked = (c.command("buy it for me") as Turn.Said).text
        assertEquals("That takes you to shop.example.com to buy it. I'll open the page; nothing is paid until you confirm the order there yourself. Go ahead?", asked)
        assertTrue(opened.isEmpty())
        assertEquals(Turn.Said("It's open. Tell me what to tap, and I'll ask before anything that pays."), c.command("yes"))
        assertEquals(listOf(result.link), opened)
    }

    @Test
    fun aNoToBuyingOpensNothingAndALateYesDoesNotCount() = runTest {
        val c = conductor(backgroundScope)
        finishedJob(c, this)
        c.command("buy it")
        assertEquals(Turn.Said("Okay, I won't."), c.command("no"))
        assertTrue(opened.isEmpty())
        c.command("buy it")
        clock += 61_000
        assertEquals(Turn.Pass, c.command("yes"))
        assertNull(opened.firstOrNull())
    }
}
