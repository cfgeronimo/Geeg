package app.geeg.dot

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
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
    private val worker = object : PhoneWork {
        override suspend fun ready() = ready
        override suspend fun run(task: String, progress: (String) -> Unit): PhoneWork.Result? {
            worked += task
            this@PhoneJobsTest.progress = progress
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

        assertTrue(turn.toString(), turn is Turn.Said && turn.text in Conductor.ACKS)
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
