package app.geeg.dot

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/** The laptop's jobs as the phone remembers them, across restarts. */
class DotJobStoreTest {
    @get:Rule val folder = TemporaryFolder()

    private val file by lazy { File(folder.root, "dot_jobs.json") }

    private fun job(id: String, state: DotJob.State = DotJob.State.WORKING, at: Long = 0, text: String? = null) =
        DotJob(id, "task $id", state, laptopState = "queued", startedAt = at, updatedAt = at, text = text, kind = "LONG_RESEARCH", swarm = true)

    @Test
    fun jobsAreListedNewestFirstAndSurviveARestart() {
        val store = DotJobStore(file)
        store.put(job("t1", at = 100))
        store.put(job("t2", DotJob.State.DONE, at = 200, text = "Line one.\nLine \"two\" with a tab\t."))
        assertEquals(listOf("t2", "t1"), store.jobs.value.map { it.id })

        val again = DotJobStore(file)
        assertEquals(store.jobs.value, again.jobs.value)
        assertEquals("Line one.\nLine \"two\" with a tab\t.", again.get("t2")!!.text)
    }

    @Test
    fun aJobIsChangedInPlaceAndAnUnknownOneIsLeftAlone() {
        val store = DotJobStore(file)
        store.put(job("t1"))
        val changed = store.update("t1") { it.copy(state = DotJob.State.DONE, told = true) }
        assertEquals(DotJob.State.DONE, changed!!.state)
        assertTrue(DotJobStore(file).get("t1")!!.told)
        assertNull(store.update("t9") { it.copy(told = true) })
        assertEquals(1, store.jobs.value.size)
    }

    @Test
    fun puttingTheSameIdAgainReplacesIt() {
        val store = DotJobStore(file)
        store.put(job("t1", at = 100))
        store.put(job("t1", DotJob.State.FAILED, at = 100))
        assertEquals(listOf(DotJob.State.FAILED), store.jobs.value.map { it.state })
    }

    @Test
    fun onlySoManyAreKeptAndOpenWorkIsNeverDropped() {
        val store = DotJobStore(file, max = 3)
        store.put(job("t1", DotJob.State.WORKING, at = 1))
        store.put(job("t2", DotJob.State.DONE, at = 2))
        store.put(job("t3", DotJob.State.DONE, at = 3))
        store.put(job("t4", DotJob.State.DONE, at = 4))
        // The oldest finished one went; the older open one stayed.
        assertEquals(listOf("t4", "t3", "t1"), store.jobs.value.map { it.id })
    }

    @Test
    fun aRemovedJobIsGone() {
        val store = DotJobStore(file)
        store.put(job("t1"))
        store.remove("t1")
        assertTrue(DotJobStore(file).jobs.value.isEmpty())
    }

    @Test
    fun aBrokenFileStartsEmptyInsteadOfCrashing() {
        file.writeText("{ not json")
        assertTrue(DotJobStore(file).jobs.value.isEmpty())
    }

    @Test
    fun withNoFileItStillWorksInMemory() {
        val store = DotJobStore(null)
        store.put(job("t1"))
        assertEquals("t1", store.jobs.value.single().id)
    }
}
