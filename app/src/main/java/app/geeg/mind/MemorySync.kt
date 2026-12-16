package app.geeg.mind

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import org.json.JSONArray
import org.json.JSONObject

/**
 * The phone side of the memory sync (docs/MEMORY_SYNC.md on the laptop branch, wire format 1; finish
 * plan step 7.1). The N30's memory is the only writer. This keeps a change log (seq, id, v, put or
 * forget) and posts it to the laptop app's /mind/sync, which keeps a read copy. "Forget" travels too.
 * The laptop's own learnings come back only as suggestions; the phone takes them by rule.
 *
 * Changes are found by comparing the memory with what was last logged, so every way of writing
 * memory (chat, the Memory screen, notes, the nightly reflection) is covered without hooks.
 */
interface SyncStore {
    data class Row(val seq: Long, val id: Long, val v: Int, val op: String)
    data class Handled(val sid: Long, val accepted: Boolean, val id: Long?)

    /** Item id to (version, content hash) for everything logged as present. */
    fun shadow(): Map<Long, Pair<Int, Int>>
    /** Appends a log row and updates the shadow; [hash] null means forgotten. Returns the new seq. */
    fun record(id: Long, v: Int, hash: Int?): Long
    fun after(seq: Long, limit: Int): List<Row>
    fun maxSeq(): Long
    var ack: Long
    fun handled(): List<Handled>
    fun addHandled(h: Handled)
    fun clearHandled(sids: Collection<Long>)
}

class MemorySync(
    private val memory: MemoryStore,
    private val store: SyncStore,
    /** Posts a JSON body to the laptop's /mind/sync. Null when no route answered. */
    private val post: suspend (String) -> Reply?,
    private val now: () -> Long = System::currentTimeMillis,
    /**
     * The phone's plain notes (not the filed ones, which would add to memory a second time). A note from
     * the laptop is kept there too, linked to its memory item, so "what's my note about…" finds it and
     * "forget…" removes both.
     */
    private val notes: app.geeg.tools.NotesStore? = null,
    /**
     * Applies a personality suggestion inside the phone's own limits (trait, delta, text, why): true
     * when a trait moved, false when the limits declined it, null to leave it open for later (the
     * feature is off). Without this, trait suggestions stay open, as before.
     */
    private val traits: ((String?, Double?, String?, String?) -> Boolean?)? = null,
) {
    data class Reply(val code: Int, val body: String)

    enum class Outcome { SYNCED, UNREACHABLE, REFUSED }

    /** Logs what changed since the last look. Returns how many rows were added. */
    @Synchronized
    fun diff(): Int {
        val items = memory.all().associateBy { it.id }
        val shadow = store.shadow()
        var added = 0
        for ((id, item) in items) {
            val known = shadow[id]
            val hash = hashOf(item)
            if (known == null) { store.record(id, 1, hash); added++ }
            else if (known.second != hash) { store.record(id, known.first + 1, hash); added++ }
        }
        for ((id, known) in shadow) if (id !in items) { store.record(id, known.first + 1, null); added++ }
        return added
    }

    /** One full exchange with the laptop: send what is new, take the ack and the suggestions. */
    suspend fun syncOnce(): Outcome {
        var full = false
        repeat(MAX_ROUNDS) {
            diff()
            val reply = (if (full) sendFull() else sendChanges()) ?: return Outcome.UNREACHABLE
            if (reply.code == 409) { if (full) return Outcome.REFUSED; full = true; return@repeat }
            if (reply.code != 200) return Outcome.REFUSED
            val json = runCatching { JSONObject(reply.body) }.getOrNull() ?: return Outcome.REFUSED
            store.ack = json.optLong("ack", store.ack)
            store.clearHandled(sentHandled)
            if (json.optBoolean("need_full")) { if (full) return Outcome.REFUSED; full = true; return@repeat }
            full = false
            val accepted = takeSuggestions(json.optJSONArray("suggestions"))
            // Something new to tell the laptop (more log rows, accepted suggestions)? Go round again.
            if (accepted == 0 && store.maxSeq() <= store.ack && store.handled().isEmpty()) return Outcome.SYNCED
        }
        return Outcome.SYNCED
    }

    private var sentHandled: List<Long> = emptyList()

    private suspend fun sendChanges(): Reply? {
        val items = memory.all().associateBy { it.id }
        val changes = JSONArray()
        for (row in store.after(store.ack, PAGE)) {
            val item = items[row.id]
            // A put whose item is gone since goes out as a forget, so the seq numbers have no gap.
            changes.put(if (row.op == PUT && item != null) put(row.seq, row.v, item) else forget(row.seq, row.id, row.v))
        }
        return post(body(full = false, more = false, changes = changes))
    }

    private suspend fun sendFull(): Reply? {
        val seq = store.maxSeq()
        val versions = store.shadow()
        val pages = memory.all().chunked(PAGE).ifEmpty { listOf(emptyList()) }
        var last: Reply? = null
        pages.forEachIndexed { i, page ->
            val changes = JSONArray()
            page.forEach { changes.put(put(seq, versions[it.id]?.first ?: 1, it)) }
            last = post(body(full = true, more = i < pages.lastIndex, changes = changes)) ?: return null
            if (last!!.code != 200) return last
        }
        return last
    }

    private fun body(full: Boolean, more: Boolean, changes: JSONArray): String {
        val handled = store.handled()
        sentHandled = handled.map { it.sid }
        return JSONObject()
            .put("format", FORMAT).put("device", "n30").put("since", store.ack).put("full", full)
            .apply { if (full) put("more", more) }
            .put("changes", changes)
            .put(
                "handled",
                JSONArray().apply {
                    handled.forEach { h ->
                        put(JSONObject().put("sid", h.sid).put("accepted", h.accepted).apply { h.id?.let { put("id", it.toString()) } })
                    }
                },
            )
            .toString()
    }

    private fun put(seq: Long, v: Int, item: MemoryItem) = JSONObject()
        .put("seq", seq).put("op", PUT).put("id", item.id.toString()).put("v", v)
        .put("category", item.category.name).put("text", item.text.take(MAX_TEXT))
        .put("source", "n30").put("pinned", false)
        .put("created", item.at / 1000).put("updated", item.updated / 1000).put("origin", item.source)
        // Replaced by a newer item: the laptop shows it as superseded, not deleted.
        .apply { if (!item.current) put("superseded", item.superseded / 1000) }

    private fun forget(seq: Long, id: Long, v: Int) =
        JSONObject().put("seq", seq).put("op", FORGET).put("id", id.toString()).put("v", v)

    /**
     * The rule for the laptop's suggestions: Geeg's own working knowledge (lessons, how-tos, scripts,
     * notes) is saved, once, and cfg can edit or forget it on the Memory screen. So is anything cfg
     * asked the laptop to remember in words (marked "explicit"), whatever its category. Anything else about cfg
     * (facts, preferences, people, plans, events) and personality nudges are left open: they are
     * cfg's to decide, so they stay unanswered until a screen for them exists. Returns how many were saved.
     */
    private fun takeSuggestions(list: JSONArray?): Int {
        list ?: return 0
        val open = store.handled().map { it.sid }.toSet()
        var saved = 0
        for (i in 0 until list.length()) {
            val s = list.optJSONObject(i) ?: continue
            val sid = s.optLong("sid", -1)
            if (sid < 0 || sid in open) continue
            if (s.optString("kind") == "uses") {
                // H9: how often the laptop used each item since it last said, so the phone's clean-up
                // doesn't drop a lesson the laptop leans on. Answered once, like any suggestion.
                val counts = s.optJSONObject("counts")
                val byId = counts?.keys()?.asSequence()?.mapNotNull { k -> k.toLongOrNull()?.let { it to counts.optInt(k, 0) } }?.toMap().orEmpty()
                runCatching { memory.addUses(byId.filterValues { it > 0 }) }
                store.addHandled(SyncStore.Handled(sid, true, null))
                continue
            }
            if (s.optString("kind") == "trait") {
                // The phone decides: within its daily and overall limits the nudge is applied and logged, else declined.
                val apply = traits ?: continue
                val delta = if (s.has("delta")) s.optDouble("delta").takeIf { !it.isNaN() } else null
                val moved = runCatching { apply(s.optString("trait").ifBlank { null }, delta, s.optString("text").ifBlank { null }, s.optString("why").ifBlank { null }) }.getOrNull() ?: continue
                store.addHandled(SyncStore.Handled(sid, moved, null))
                continue
            }
            if (s.optString("kind") != "memory") continue
            val category = MemoryCategory.entries.firstOrNull { it.name == s.optString("category") } ?: continue
            val text = s.optString("text").trim()
            // "explicit": cfg typed "remember that…" on the laptop, which no longer writes memory itself.
            val asked = s.optBoolean("explicit")
            if ((!asked && category !in AUTO_ACCEPT) || text.isEmpty() || text.length > MAX_TEXT) continue
            if (Secrets.looksSecret(text)) { store.addHandled(SyncStore.Handled(sid, false, null)); continue }
            val same = memory.all().firstOrNull { it.text.equals(text, ignoreCase = true) }
            val id = same?.id ?: run {
                val at = now()
                val noteId = if (category == MemoryCategory.NOTE) notes?.let { runCatching { it.add(text, at) }.getOrNull() } else null
                // What cfg typed on the laptop is cfg's own; anything else is the laptop's note.
                memory.addFrom(if (asked) MemoryItem.SOURCE_CFG else MemoryItem.SOURCE_LAPTOP, category, text, at, noteId).also { saved++ }
            }
            store.addHandled(SyncStore.Handled(sid, true, id))
        }
        return saved
    }

    /**
     * Keeps the laptop's copy current for as long as the caller's scope lives: a sync when memory
     * changed, when the laptop came back, and every [HEARTBEAT_MS] to collect suggestions.
     */
    suspend fun run(enabled: () -> Boolean, connected: () -> Boolean, pause: suspend (Long) -> Unit = { kotlinx.coroutines.delay(it) }) {
        var lastHash: Int? = null
        var lastSync = 0L
        var wasConnected = false
        while (true) {
            if (enabled()) {
                val hash = runCatching { memory.all().sumOf { hashOf(it) * 31 + it.id.toInt() } }.getOrNull()
                val up = connected()
                val due = hash != lastHash || now() - lastSync >= HEARTBEAT_MS || (up && !wasConnected)
                if (hash != null && due && runCatching { syncOnce() }.getOrNull() == Outcome.SYNCED) {
                    lastHash = hash
                    lastSync = now()
                }
                wasConnected = up
            }
            pause(TICK_MS)
        }
    }

    companion object {
        const val FORMAT = 1
        const val PAGE = 200
        const val MAX_TEXT = 2_000
        const val MAX_ROUNDS = 6
        const val TICK_MS = 5_000L
        /** Also how soon something cfg typed on the laptop ("remember that ...") reaches the phone. */
        const val HEARTBEAT_MS = 60_000L
        const val PUT = "put"
        const val FORGET = "forget"
        val AUTO_ACCEPT = setOf(MemoryCategory.LESSON, MemoryCategory.DOC, MemoryCategory.SCRIPT, MemoryCategory.NOTE)

        /** What counts as a change: the category and the words. Use counts and times do not. */
        fun hashOf(item: MemoryItem): Int = (31 * item.category.name.hashCode() + item.text.hashCode()).let { h ->
            // Unchanged for current items, so the upgrade doesn't make every item look edited.
            if (item.current) h else 31 * h + item.superseded.hashCode()
        }
    }
}

/** The change log, the last acknowledged seq and the answered suggestions, in geeg_sync.db. */
class SqliteSyncStore(context: Context) : SQLiteOpenHelper(context, "geeg_sync.db", null, 1), SyncStore {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE log (seq INTEGER PRIMARY KEY AUTOINCREMENT, id INTEGER NOT NULL, v INTEGER NOT NULL, op TEXT NOT NULL)")
        db.execSQL("CREATE TABLE shadow (id INTEGER PRIMARY KEY, v INTEGER NOT NULL, hash INTEGER NOT NULL)")
        db.execSQL("CREATE TABLE state (k TEXT PRIMARY KEY, v INTEGER NOT NULL)")
        db.execSQL("CREATE TABLE handled (sid INTEGER PRIMARY KEY, accepted INTEGER NOT NULL, id INTEGER)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    override fun shadow(): Map<Long, Pair<Int, Int>> = buildMap {
        readableDatabase.rawQuery("SELECT id, v, hash FROM shadow", null).use { c ->
            while (c.moveToNext()) put(c.getLong(0), c.getInt(1) to c.getInt(2))
        }
    }

    override fun record(id: Long, v: Int, hash: Int?): Long {
        val db = writableDatabase
        db.beginTransaction()
        try {
            if (hash == null) db.delete("shadow", "id = ?", arrayOf(id.toString()))
            else db.insertWithOnConflict("shadow", null, ContentValues().apply { put("id", id); put("v", v); put("hash", hash) }, SQLiteDatabase.CONFLICT_REPLACE)
            val seq = db.insert("log", null, ContentValues().apply { put("id", id); put("v", v); put("op", if (hash == null) MemorySync.FORGET else MemorySync.PUT) })
            db.setTransactionSuccessful()
            return seq
        } finally {
            db.endTransaction()
        }
    }

    override fun after(seq: Long, limit: Int): List<SyncStore.Row> = buildList {
        readableDatabase.rawQuery("SELECT seq, id, v, op FROM log WHERE seq > ? ORDER BY seq LIMIT ?", arrayOf(seq.toString(), limit.toString())).use { c ->
            while (c.moveToNext()) add(SyncStore.Row(c.getLong(0), c.getLong(1), c.getInt(2), c.getString(3)))
        }
    }

    override fun maxSeq(): Long = readableDatabase.rawQuery("SELECT COALESCE(MAX(seq), 0) FROM log", null).use { c -> c.moveToFirst(); c.getLong(0) }

    override var ack: Long
        get() = readableDatabase.rawQuery("SELECT v FROM state WHERE k = 'ack'", null).use { c -> if (c.moveToFirst()) c.getLong(0) else 0L }
        set(value) {
            writableDatabase.insertWithOnConflict("state", null, ContentValues().apply { put("k", "ack"); put("v", value) }, SQLiteDatabase.CONFLICT_REPLACE)
        }

    override fun handled(): List<SyncStore.Handled> = buildList {
        readableDatabase.rawQuery("SELECT sid, accepted, id FROM handled ORDER BY sid", null).use { c ->
            while (c.moveToNext()) add(SyncStore.Handled(c.getLong(0), c.getInt(1) == 1, if (c.isNull(2)) null else c.getLong(2)))
        }
    }

    override fun addHandled(h: SyncStore.Handled) {
        writableDatabase.insertWithOnConflict(
            "handled", null,
            ContentValues().apply { put("sid", h.sid); put("accepted", if (h.accepted) 1 else 0); h.id?.let { put("id", it) } },
            SQLiteDatabase.CONFLICT_REPLACE,
        )
    }

    override fun clearHandled(sids: Collection<Long>) {
        sids.forEach { writableDatabase.delete("handled", "sid = ?", arrayOf(it.toString())) }
    }
}
