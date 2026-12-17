package app.geeg.mind

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.test.runTest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** Phone side of the memory sync, against a small stand-in for the laptop's /mind/sync (wire format 1). */
@RunWith(RobolectricTestRunner::class)
class MemorySyncTest {

    private class FakeMemory : MemoryStore {
        val items = linkedMapOf<Long, MemoryItem>()
        val noteIds = mutableMapOf<Long, Long>()
        private var next = 1L
        override fun add(category: MemoryCategory, text: String, at: Long, noteId: Long?): Long {
            val id = next++
            items[id] = MemoryItem(id, category, text, at)
            if (noteId != null) noteIds[id] = noteId
            return id
        }
        override fun all() = items.values.toList()
        override fun used(ids: Collection<Long>) { ids.forEach { id -> items[id]?.let { items[id] = it.copy(uses = it.uses + 1) } } }
        override fun forgetNote(noteId: Long) { noteIds.filterValues { it == noteId }.keys.forEach { items.remove(it) } }
        override fun forget(id: Long) { items.remove(id) }
        override fun update(id: Long, category: MemoryCategory, text: String) { items[id] = items.getValue(id).copy(category = category, text = text) }
    }

    /** The laptop: applies puts and forgets in seq order, asks for a full sync on a gap, queues suggestions. */
    private class FakeLaptop {
        val copy = sortedMapOf<String, Pair<Int, String>>()
        var ack = 0L
        var down = false
        var fresh = false
        val suggestions = mutableListOf<JSONObject>()
        val bodies = mutableListOf<JSONObject>()
        private var fullSeen: MutableSet<String>? = null

        fun post(body: String): MemorySync.Reply? {
            if (down) return null
            val json = JSONObject(body).also(bodies::add)
            val handled = json.getJSONArray("handled")
            for (i in 0 until handled.length()) suggestions.removeAll { it.getLong("sid") == handled.getJSONObject(i).getLong("sid") }
            val full = json.getBoolean("full")
            if (!full && (fresh || json.getLong("since") != ack)) return reply(needFull = true)
            val changes = json.getJSONArray("changes")
            if (full && fullSeen == null) fullSeen = mutableSetOf()
            for (i in 0 until changes.length()) {
                val c = changes.getJSONObject(i)
                if (!full && c.getLong("seq") != ack + 1) return reply(needFull = true)
                if (c.getString("op") == "put") {
                    if ((copy[c.getString("id")]?.first ?: 0) <= c.getInt("v")) copy[c.getString("id")] = c.getInt("v") to c.getString("text")
                    fullSeen?.add(c.getString("id"))
                } else copy.remove(c.getString("id"))
                ack = maxOf(ack, c.getLong("seq"))
            }
            if (full && !json.optBoolean("more")) {
                copy.keys.retainAll(fullSeen!!)
                fullSeen = null
                fresh = false
                ack = maxOf(ack, json.getLong("since"))
            }
            return reply(needFull = false)
        }

        private fun reply(needFull: Boolean) = MemorySync.Reply(
            200,
            JSONObject().put("format", 1).put("ack", ack).put("need_full", needFull).put("items", copy.size)
                .put("suggestions", JSONArray(suggestions.map { JSONObject(it.toString()) })).toString(),
        )
    }

    private val context: Context = ApplicationProvider.getApplicationContext()
    private val memory = FakeMemory()
    private val store = SqliteSyncStore(context)
    private val laptop = FakeLaptop()
    private val sync = MemorySync(memory, store, post = { laptop.post(it) }, now = { 1_797_400_000_000 })

    @Test
    fun addsEditsAndForgetsReachTheLaptopInOrder() = runTest {
        val a = memory.add(MemoryCategory.PREFERENCE, "Prefers metric units", 1_797_400_000_000)
        val b = memory.add(MemoryCategory.FACT, "Lives in a house with a garage", 1_797_400_000_000)
        assertEquals(MemorySync.Outcome.SYNCED, sync.syncOnce())
        assertEquals(mapOf("$a" to (1 to "Prefers metric units"), "$b" to (1 to "Lives in a house with a garage")), laptop.copy.toMap())
        val first = laptop.bodies.first().getJSONArray("changes").getJSONObject(0)
        assertEquals("PREFERENCE", first.getString("category"))
        assertEquals(1_797_400_000L, first.getLong("created"))

        memory.update(a, MemoryCategory.PREFERENCE, "Prefers metric units, except miles for driving")
        memory.forget(b)
        assertEquals(MemorySync.Outcome.SYNCED, sync.syncOnce())
        assertEquals(mapOf("$a" to (2 to "Prefers metric units, except miles for driving")), laptop.copy.toMap())
        assertEquals(store.maxSeq(), laptop.ack)
        assertEquals(laptop.ack, store.ack)
    }

    @Test
    fun usingAnItemIsNotAChangeAndAnIdleSyncSendsNothingNew() = runTest {
        val a = memory.add(MemoryCategory.FACT, "x", 0)
        sync.syncOnce()
        memory.used(listOf(a))
        assertEquals(0, sync.diff())
        sync.syncOnce()
        assertEquals(0, laptop.bodies.last().getJSONArray("changes").length())
    }

    @Test
    fun whileTheLaptopIsAwayChangesWaitAndThenAllArrive() = runTest {
        laptop.down = true
        val a = memory.add(MemoryCategory.FACT, "one", 0)
        assertEquals(MemorySync.Outcome.UNREACHABLE, sync.syncOnce())
        memory.add(MemoryCategory.FACT, "two", 0)
        memory.forget(a)
        laptop.down = false
        assertEquals(MemorySync.Outcome.SYNCED, sync.syncOnce())
        assertEquals(listOf("two"), laptop.copy.values.map { it.second })
        // "one" was forgotten before it was ever sent: its put went out as a forget, never as text.
        assertFalse(laptop.bodies.any { it.toString().contains("\"one\"") })
    }

    @Test
    fun aFreshLaptopGetsAFullCopyAndLosesWhatThePhoneNoLongerHas() = runTest {
        memory.add(MemoryCategory.FACT, "kept", 0)
        sync.syncOnce()
        laptop.copy["999"] = 1 to "stale item the phone forgot long ago"
        laptop.fresh = true
        memory.add(MemoryCategory.FACT, "new", 0)
        assertEquals(MemorySync.Outcome.SYNCED, sync.syncOnce())
        assertEquals(listOf("kept", "new"), laptop.copy.values.map { it.second })
        assertTrue(laptop.bodies.any { it.getBoolean("full") })
        assertEquals(laptop.ack, store.ack)
    }

    @Test
    fun aLessonSuggestionIsSavedOnceAndAnsweredButThingsAboutCfgAndTraitsStayOpen() = runTest {
        laptop.suggestions += JSONObject().put("sid", 7).put("kind", "memory").put("category", "LESSON").put("text", "Short answers work better in calls")
        laptop.suggestions += JSONObject().put("sid", 8).put("kind", "trait").put("trait", "humor").put("delta", 0.05)
        laptop.suggestions += JSONObject().put("sid", 9).put("kind", "memory").put("category", "FACT").put("text", "cfg has a dog")
        assertEquals(MemorySync.Outcome.SYNCED, sync.syncOnce())

        val lesson = memory.all().single()
        assertEquals(MemoryCategory.LESSON to "Short answers work better in calls", lesson.category to lesson.text)
        assertEquals(listOf(8L, 9L), laptop.suggestions.map { it.getLong("sid") })
        assertEquals(1 to "Short answers work better in calls", laptop.copy["${lesson.id}"])
        assertTrue(store.handled().isEmpty())
        sync.syncOnce()
        assertEquals(1, memory.all().size)
    }

    @Test
    fun whatCfgToldTheLaptopToRememberIsSavedWhateverItsCategory() = runTest {
        laptop.suggestions += JSONObject().put("sid", 3).put("kind", "memory").put("category", "PREFERENCE")
            .put("text", "Likes the thermostat at 68").put("explicit", true)
        assertEquals(MemorySync.Outcome.SYNCED, sync.syncOnce())
        assertEquals(listOf(MemoryCategory.PREFERENCE to "Likes the thermostat at 68"), memory.all().map { it.category to it.text })
        assertTrue(laptop.suggestions.isEmpty())
        assertEquals(1, laptop.copy.size)
    }

    @Test
    fun aNoteFromTheLaptopIsANoteCfgCanFindAndForgetOnThePhone() = runTest {
        // On the N30 (Dec 15) "forget that the laptop test word is mango" answered "I couldn't find that
        // note": the laptop's note was only in memory, not among the notes that note.find and note.forget use.
        val notes = app.geeg.tools.MemoryNotes()
        val withNotes = MemorySync(memory, store, post = { laptop.post(it) }, notes = notes)
        laptop.suggestions += JSONObject().put("sid", 12).put("kind", "memory").put("category", "NOTE")
            .put("text", "the laptop test word is mango").put("explicit", true)
        assertEquals(MemorySync.Outcome.SYNCED, withNotes.syncOnce())

        val note = notes.search("laptop test word", 1).single()
        assertEquals("the laptop test word is mango", note.text)
        assertEquals(1, memory.all().count { it.text == note.text })
        assertTrue(FiledNotes(notes, memory).delete(note.id))
        assertTrue(memory.all().none { "mango" in it.text })
    }

    @Test
    fun somethingTypedOnTheLaptopReachesThePhoneWithinAMinute() = runTest {
        // On the N30 (Dec 16) "remember that the laptop test word is mango" waited for the 15-minute
        // heartbeat, because nothing changed on the phone to start a sync.
        var clock = 1_797_400_000_000
        val timed = MemorySync(memory, store, post = { laptop.post(it) }, now = { clock })
        memory.add(MemoryCategory.FACT, "cfg has a dog", 0)
        var ticks = 0
        val stop = kotlinx.coroutines.CancellationException("done")
        try {
            timed.run(enabled = { true }, connected = { true }, pause = { ms ->
                clock += ms
                ticks++
                if (ticks == 2) {
                    laptop.suggestions += JSONObject().put("sid", 11).put("kind", "memory").put("category", "NOTE")
                        .put("text", "the laptop test word is mango").put("explicit", true)
                }
                if (memory.all().any { it.text == "the laptop test word is mango" } || clock > 1_797_400_000_000 + 5 * 60_000) throw stop
            })
        } catch (e: kotlinx.coroutines.CancellationException) {
            if (e !== stop) throw e
        }
        assertTrue(memory.all().any { it.text == "the laptop test word is mango" })
        assertTrue("took ${(clock - 1_797_400_000_000) / 1000} s", clock - 1_797_400_000_000 <= 75_000)
    }

    @Test
    fun aRefusalIsReportedAndNothingIsLost() = runTest {
        memory.add(MemoryCategory.FACT, "x", 0)
        val refused = MemorySync(memory, store, post = { MemorySync.Reply(401, "") })
        assertEquals(MemorySync.Outcome.REFUSED, refused.syncOnce())
        assertEquals(0L, store.ack)
        assertEquals(MemorySync.Outcome.SYNCED, sync.syncOnce())
        assertEquals(1, laptop.copy.size)
        assertNull(laptop.copy["2"])
    }

    @Test
    fun traitSuggestionsAreAnsweredByThePhonesOwnLimitsOrLeftOpenWhenOff() = runTest {
        val personality = Personality(Personality.TraitLog.InMemory(), { 1_797_400_000_000 })
        var on = false
        val withTraits = MemorySync(memory, store, post = { laptop.post(it) },
            traits = { trait, delta, text, why -> if (on) personality.fromLaptop(trait, delta, text, why) else null })
        laptop.suggestions += JSONObject().put("sid", 21).put("kind", "trait").put("text", "patience +0.1").put("why", "asked twice for slower steps")
        laptop.suggestions += JSONObject().put("sid", 22).put("kind", "trait").put("text", "patience +0.1")
        laptop.suggestions += JSONObject().put("sid", 23).put("kind", "trait").put("text", "obedience +0.1")

        // Smart conversation off: nothing moves and the suggestions stay open.
        assertEquals(MemorySync.Outcome.SYNCED, withTraits.syncOnce())
        assertEquals(3, laptop.suggestions.size)
        assertEquals(0.5, personality.values().getValue("patience"), 1e-9)

        on = true
        assertEquals(MemorySync.Outcome.SYNCED, withTraits.syncOnce())
        assertTrue(laptop.suggestions.isEmpty())
        // One step applied; the second the same day and the unknown trait were declined.
        assertEquals(0.6, personality.values().getValue("patience"), 1e-9)
        val answers = laptop.bodies.flatMap { b -> b.getJSONArray("handled").let { h -> (0 until h.length()).map { h.getJSONObject(it) } } }
        assertEquals(mapOf(21L to true, 22L to false, 23L to false), answers.associate { it.getLong("sid") to it.getBoolean("accepted") })
    }
}
