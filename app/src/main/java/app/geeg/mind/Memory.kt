package app.geeg.mind

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import app.geeg.tools.Note
import app.geeg.tools.NotesStore

/** The kinds of things Geeg keeps (MIND_SPEC M3). Projects, tasks and decisions live in [ProjectStore]. */
enum class MemoryCategory(val spoken: String) {
    SELF("about me"), FACT("fact"), PREFERENCE("preference"), PERSON("person"), SCRIPT("script"), DOC("doc"), EVENT("event"), NOTE("note"), LESSON("lesson"), PLAN("plan");

    companion object {
        fun named(word: String): MemoryCategory? {
            val w = word.lowercase().trimEnd('s')
            return entries.firstOrNull { it.spoken == w } ?: if (w == "people") PERSON else null
        }
    }
}

/**
 * [at] is when it was first saved and [updated] when cfg last changed it (the same until an edit).
 * [source] says who it came from: "cfg" (told or typed by cfg), "geeg" (a lesson Geeg noted itself),
 * "laptop" (a suggestion from the laptop that was accepted) or "seed" (the starter pack).
 */
data class MemoryItem(
    val id: Long,
    val category: MemoryCategory,
    val text: String,
    val at: Long,
    val uses: Int = 0,
    val updated: Long = at,
    val source: String = SOURCE_CFG,
    /** When a newer item on the same subject replaced this one (0 = still current). Kept, never sent to the model. */
    val superseded: Long = 0,
) {
    val current: Boolean get() = superseded == 0L

    /** True for what cfg said directly; the rest is Geeg's or the laptop's own note and less sure. */
    val fromCfg: Boolean get() = source == SOURCE_CFG || source == SOURCE_SEED

    companion object {
        const val SOURCE_CFG = "cfg"
        const val SOURCE_GEEG = "geeg"
        const val SOURCE_LAPTOP = "laptop"
        const val SOURCE_SEED = "seed"
    }

    /** Higher for things about cfg (Generative Agents' "importance"); used in ranking and for core memory. */
    val importance: Int get() = MemoryText.importance(category)
}

/** Sorted memory on the phone. Nothing here leaves the phone. */
interface MemoryStore {
    fun add(category: MemoryCategory, text: String, at: Long, noteId: Long? = null): Long

    /** As [add], keeping who the item came from ([MemoryItem.source]); stores without that just add. */
    fun addFrom(source: String, category: MemoryCategory, text: String, at: Long, noteId: Long? = null): Long =
        add(category, text, at, noteId)

    /** Adds the laptop's use counts ([id] to how often it used the item) before the next clean-up. */
    fun addUses(counts: Map<Long, Int>) = counts.forEach { (id, n) -> repeat(n.coerceIn(0, 50)) { used(listOf(id)) } }
    fun all(): List<MemoryItem>

    /** The items the model may see: everything not replaced by a newer item ([MemoryItem.superseded]). */
    fun current(): List<MemoryItem> = all().filter { it.current }

    /** Marks [id] as replaced at [at]; it stays in the store (and on the Memory screen), but never reaches the model. */
    fun supersede(id: Long, at: Long) {}

    /**
     * Adds an item and retires older current items it replaces (Mem0's ADD/UPDATE idea): same
     * category and exactly the same subject ([Supersede.subject]), e.g. "water the plants every 4
     * days" replaces "… every 3 days". Two items with different subjects ("Sam from work's
     * birthday" and "Sam my cousin's birthday") are both kept. Returns the new id.
     */
    fun addReplacing(category: MemoryCategory, text: String, at: Long, noteId: Long? = null): Long {
        val replaced = Supersede.replaced(current(), category, text)
        val id = add(category, text, at, noteId)
        replaced.forEach { supersede(it.id, at) }
        return id
    }
    fun used(ids: Collection<Long>)
    fun forgetNote(noteId: Long)
    /** Removes one item. Only Geeg's own lessons are removed without asking (by [Reflection]). */
    fun forget(id: Long)
    /** cfg edits an item from the Memory screen. */
    fun update(id: Long, category: MemoryCategory, text: String)

    fun list(category: MemoryCategory, limit: Int = 5): List<MemoryItem> =
        current().filter { it.category == category }.sortedByDescending { it.at }.take(limit)

    /** Keyword match ranked by overlap, then category, then how recent it is, then how often it was used. */
    fun search(query: String, limit: Int = 3, categories: Set<MemoryCategory>? = null): List<MemoryItem> {
        val words = MemoryText.words(query)
        if (words.isEmpty()) return emptyList()
        return current()
            .filter { categories == null || it.category in categories }
            .map { it to MemoryText.words(it.text).count { w -> w in words } }
            .filter { it.second > 0 }
            .sortedWith(
                compareByDescending<Pair<MemoryItem, Int>> { it.second }
                    .thenByDescending { it.first.importance }
                    // Newest first, before use count: "my gym is B" in June beats the older, more used "my gym is A".
                    .thenByDescending { it.first.updated }
                    .thenByDescending { it.first.uses },
            )
            .take(limit)
            .map { it.first }
    }

    /** Core memory (Letta's idea): the few things about cfg that always go to the model. */
    fun core(limit: Int = 3): List<MemoryItem> =
        current().filter { it.category in CORE && isAboutCfg(it.text) }
            .sortedWith(compareByDescending<MemoryItem> { it.importance }.thenByDescending { it.uses }.thenByDescending { it.at })
            .take(limit)

    /**
     * Only short notes about cfg ride along with every answer. A long text or a set of
     * instructions (a pasted workflow, "after every task …") stays searchable but is never
     * always-on: models took such an item as an order and added its headings to plain answers.
     */
    private fun isAboutCfg(text: String): Boolean = text.length <= CORE_CHARS && !ORDERS.containsMatchIn(text)

    private companion object {
        val CORE = setOf(MemoryCategory.FACT, MemoryCategory.PERSON, MemoryCategory.PREFERENCE)
        const val CORE_CHARS = 200
        val ORDERS = Regex("""\b(workflow|after every|after each|step \d|steps?:|you must|you should always|instructions?|checklist|template)\b|^[A-Z][\w ]{2,30}: (here|this) is\b""", RegexOption.IGNORE_CASE)
    }
}

/**
 * When a new item replaces an old one. The subject is the words before the first "is / are / was /
 * every / costs / lives / works" (small words like "my" and "the" left out); the rest is the value.
 * Only an exact subject match in the same category replaces, so a guess never retires a fact.
 */
object Supersede {
    private val VERB = Regex("""\b(is|are|was|were|every|costs?|lives|works)\b""", RegexOption.IGNORE_CASE)
    private val SMALL = setOf("my", "the", "a", "an", "our", "i", "that", "remember", "note")

    fun subject(text: String): Set<String>? {
        val m = VERB.find(text) ?: return null
        val value = text.substring(m.range.last + 1).trim()
        if (value.isEmpty()) return null
        val words = text.substring(0, m.range.first).lowercase().replace(Regex("[^\\p{L}\\p{N}' ]"), " ")
            .split(' ').map { it.trim('\'') }.filter { it.isNotEmpty() && it !in SMALL }
        return words.toSet().takeIf { it.isNotEmpty() && words.size <= 6 }
    }

    fun replaced(items: List<MemoryItem>, category: MemoryCategory, text: String): List<MemoryItem> {
        val key = subject(text) ?: return emptyList()
        return items.filter { it.current && it.category == category && !it.text.equals(text, ignoreCase = true) && subject(it.text) == key }
    }
}

object MemoryText {
    fun importance(category: MemoryCategory): Int = when (category) {
        MemoryCategory.FACT, MemoryCategory.PERSON -> 3
        MemoryCategory.PREFERENCE, MemoryCategory.EVENT, MemoryCategory.LESSON -> 2
        else -> 1
    }

    private val stop = setOf("what", "when", "where", "which", "about", "that", "this", "with", "have", "your", "from", "there", "they", "tell", "know", "does", "will", "would", "could", "should")

    fun words(s: String): Set<String> =
        s.lowercase().replace(Regex("[^\\p{L}\\p{N} ]"), " ").split(' ')
            .filter { it.length > 3 && it !in stop }.map { it.removeSuffix("s") }.toSet()

    /** Rules first (MIND_SPEC M3); NOTE when nothing fits. */
    fun categorize(text: String): MemoryCategory {
        val t = text.trim().lowercase()
        return when {
            Regex("""(^#!|\btermux\b|\bscript\b|\bbash\b|\bpython\b|\badb\b)""").containsMatchIn(t) -> MemoryCategory.SCRIPT
            Regex("""^(how to|steps (to|for)|to \w+ you\b)|\bguide\b|\bdocs?\b""").containsMatchIn(t) -> MemoryCategory.DOC
            Regex("""\b(i|we) (like|love|hate|prefer|don'?t like|can'?t stand|enjoy)\b|\bmy favou?rite\b""").containsMatchIn(t) -> MemoryCategory.PREFERENCE
            Regex("""\b(birthday|anniversary|appointment|on (monday|tuesday|wednesday|thursday|friday|saturday|sunday)|on (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*)\b""").containsMatchIn(t) -> MemoryCategory.EVENT
            Regex("""\bis my (brother|sister|mom|mum|dad|mother|father|wife|husband|girlfriend|boyfriend|partner|friend|boss|son|daughter|cousin|aunt|uncle|grandma|grandpa|coworker|roommate)\b|^my (brother|sister|mom|mum|dad|mother|father|wife|husband|girlfriend|boyfriend|partner|friend|boss|son|daughter|cousin)('s name)? is\b""").containsMatchIn(t) -> MemoryCategory.PERSON
            Regex("""^(my|i am|i'm|i have|i live|i work)\b""").containsMatchIn(t) -> MemoryCategory.FACT
            else -> MemoryCategory.NOTE
        }
    }
}

/** For tests. */
class MemoryItems : MemoryStore {
    private val items = mutableListOf<Pair<MemoryItem, Long?>>()
    private var next = 1L
    /** The clock for [update]; tests set it. */
    var now: () -> Long = System::currentTimeMillis
    override fun add(category: MemoryCategory, text: String, at: Long, noteId: Long?) =
        next++.also { items += MemoryItem(it, category, text, at) to noteId }
    override fun addFrom(source: String, category: MemoryCategory, text: String, at: Long, noteId: Long?) =
        next++.also { items += MemoryItem(it, category, text, at, source = source) to noteId }
    override fun all() = items.map { it.first }
    override fun used(ids: Collection<Long>) {
        items.replaceAll { (m, n) -> (if (m.id in ids) m.copy(uses = m.uses + 1) else m) to n }
    }
    override fun forgetNote(noteId: Long) {
        items.removeAll { it.second == noteId }
    }
    override fun forget(id: Long) {
        items.removeAll { it.first.id == id }
    }
    override fun update(id: Long, category: MemoryCategory, text: String) {
        items.replaceAll { (m, n) -> (if (m.id == id) m.copy(category = category, text = text, updated = now()) else m) to n }
    }
    override fun supersede(id: Long, at: Long) {
        items.replaceAll { (m, n) -> (if (m.id == id) m.copy(superseded = at) else m) to n }
    }
}

/**
 * The notes the phone tools keep, also filed in sorted memory: every new note gets a category, and
 * a forgotten note leaves memory too. The notes themselves stay where they were.
 */
class FiledNotes(private val notes: NotesStore, private val memory: MemoryStore, private val forgotten: Forgotten? = null) : NotesStore {
    override fun add(text: String, at: Long): Long =
        notes.add(text, at).also { id -> runCatching { memory.addReplacing(MemoryText.categorize(text), text, at, id) } }
    override fun search(query: String, limit: Int) = notes.search(query, limit)
    override fun recent(limit: Int) = notes.recent(limit)
    override fun delete(id: Long): Boolean {
        // The text is needed for the forgotten list before the note is gone.
        val text = runCatching { notes.recent(Int.MAX_VALUE).firstOrNull { it.id == id }?.text }.getOrNull()
        return notes.delete(id).also {
            if (it) {
                runCatching { memory.forgetNote(id) }
                if (text != null) runCatching { forgotten?.add(text) }
            }
        }
    }
}

/** Geeg's starter memory (docs/BASE_MEMORY.md): `CATEGORY<TAB>text` lines, `#` for comments. */
object Seed {
    fun parse(text: String): List<Pair<MemoryCategory, String>> = text.lineSequence()
        .map { it.trim() }
        .filter { it.isNotEmpty() && !it.startsWith("#") }
        .mapNotNull { line ->
            val parts = line.split('\t', limit = 2)
            val category = parts.getOrNull(0)?.let { runCatching { MemoryCategory.valueOf(it) }.getOrNull() }
            val body = parts.getOrNull(1)?.trim()
            if (category == null || body.isNullOrEmpty()) null else category to body
        }
        .toList()

    /** Pack [version] (1, 2, …) from `assets/mind/seed_v<version>.tsv` (kept in app/src/live/assets: live builds only, never the farm build). */
    fun load(context: Context, version: Int): List<Pair<MemoryCategory, String>> =
        runCatching { context.assets.open("mind/seed_v$version.tsv").bufferedReader().use { parse(it.readText()) } }.getOrDefault(emptyList())
}

/**
 * SQLite on the phone (`geeg_memory.db`). On first open it files a copy of every existing note
 * (notes are never deleted) and the starter pack, marked "seed".
 */
class SqliteMemory(
    context: Context,
    private val existing: NotesStore?,
    /** The starter pack by version; each database version adds one pack. */
    private val seed: (Int) -> List<Pair<MemoryCategory, String>> = { Seed.load(context, it) },
) : SQLiteOpenHelper(context, "geeg_memory.db", null, 5), MemoryStore {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            "CREATE TABLE memory (id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, text TEXT NOT NULL, " +
                "at INTEGER NOT NULL, uses INTEGER NOT NULL DEFAULT 0, note_id INTEGER, source TEXT NOT NULL DEFAULT 'cfg', " +
                "updated INTEGER NOT NULL DEFAULT 0, superseded INTEGER NOT NULL DEFAULT 0)",
        )
        runCatching { existing?.recent(Int.MAX_VALUE) }.getOrNull().orEmpty().forEach { note: Note ->
            db.insert("memory", null, row(MemoryText.categorize(note.text), note.text, note.savedAt, note.id))
        }
        addSeed(db, 1)
        addSeed(db, 2)
    }

    /**
     * Keeps every row: v2 added the source column and pack 1, v3 pack 2, v4 the edit time (0 = never
     * edited), v5 the superseded time (0 = current) and a tidy-up: an exact repeat of another item
     * (same category and text, case and punctuation aside) is marked superseded, never deleted; cfg's
     * own copy is kept over a seed or laptop copy, else the oldest.
     */
    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        if (oldVersion < 2) {
            db.execSQL("ALTER TABLE memory ADD COLUMN source TEXT NOT NULL DEFAULT 'cfg'")
            addSeed(db, 1)
        }
        if (oldVersion < 3) addSeed(db, 2)
        if (oldVersion < 4) {
            db.execSQL("ALTER TABLE memory ADD COLUMN updated INTEGER NOT NULL DEFAULT 0")
            // Lessons were always Geeg's own notes; until now they were filed as cfg's.
            db.execSQL("UPDATE memory SET source = 'geeg' WHERE category = 'LESSON' AND source = 'cfg'")
        }
        if (oldVersion < 5) {
            db.execSQL("ALTER TABLE memory ADD COLUMN superseded INTEGER NOT NULL DEFAULT 0")
            tidy(db)
        }
    }

    /** The v5 tidy-up; the count goes to files/memory_tidy.log (ids only, never text). */
    private fun tidy(db: SQLiteDatabase) {
        val rows = db.rawQuery("SELECT id, category, text, source, at FROM memory", null).use { c ->
            buildList { while (c.moveToNext()) add(TidyRow(c.getLong(0), c.getString(1), c.getString(2), c.getString(3) ?: "cfg", c.getLong(4))) }
        }
        val repeats = MemoryTidy.repeats(rows)
        val now = System.currentTimeMillis()
        repeats.forEach { db.execSQL("UPDATE memory SET superseded = $now WHERE id = ${it}") }
        runCatching {
            java.io.File(logDir, "memory_tidy.log").appendText("$now v5 tidy: ${rows.size} items, ${repeats.size} exact repeats marked superseded: ids ${repeats.joinToString(",")}\n")
        }
    }

    private val logDir: java.io.File = context.filesDir

    private fun addSeed(db: SQLiteDatabase, version: Int) {
        val at = System.currentTimeMillis()
        runCatching { seed(version) }.getOrDefault(emptyList()).forEach { (category, text) ->
            db.insert("memory", null, row(category, text, at, null).apply { put("source", "seed") })
        }
    }

    private fun row(category: MemoryCategory, text: String, at: Long, noteId: Long?) = ContentValues().apply {
        put("category", category.name)
        put("text", text)
        put("at", at)
        if (noteId != null) put("note_id", noteId)
    }

    override fun add(category: MemoryCategory, text: String, at: Long, noteId: Long?): Long =
        writableDatabase.insert("memory", null, row(category, text, at, noteId))

    override fun addFrom(source: String, category: MemoryCategory, text: String, at: Long, noteId: Long?): Long =
        writableDatabase.insert("memory", null, row(category, text, at, noteId).apply { put("source", source) })

    override fun addUses(counts: Map<Long, Int>) {
        val db = writableDatabase
        counts.forEach { (id, n) -> if (n > 0) db.execSQL("UPDATE memory SET uses = uses + ${n.coerceAtMost(50)} WHERE id = $id") }
    }

    override fun all(): List<MemoryItem> =
        readableDatabase.rawQuery("SELECT id, category, text, at, uses, updated, source, superseded FROM memory", null).use { c ->
            buildList {
                while (c.moveToNext()) {
                    val category = runCatching { MemoryCategory.valueOf(c.getString(1)) }.getOrDefault(MemoryCategory.NOTE)
                    val at = c.getLong(3)
                    add(MemoryItem(c.getLong(0), category, c.getString(2), at, c.getInt(4), c.getLong(5).takeIf { it > 0 } ?: at, c.getString(6) ?: MemoryItem.SOURCE_CFG, c.getLong(7)))
                }
            }
        }

    override fun used(ids: Collection<Long>) {
        if (ids.isEmpty()) return
        writableDatabase.execSQL("UPDATE memory SET uses = uses + 1 WHERE id IN (${ids.joinToString(",")})")
    }

    override fun forgetNote(noteId: Long) {
        writableDatabase.delete("memory", "note_id = ?", arrayOf(noteId.toString()))
    }

    override fun forget(id: Long) {
        writableDatabase.delete("memory", "id = ?", arrayOf(id.toString()))
    }

    override fun supersede(id: Long, at: Long) {
        writableDatabase.execSQL("UPDATE memory SET superseded = $at WHERE id = $id")
    }

    override fun update(id: Long, category: MemoryCategory, text: String) {
        writableDatabase.update(
            "memory",
            ContentValues().apply { put("category", category.name); put("text", text); put("updated", System.currentTimeMillis()) },
            "id = ?",
            arrayOf(id.toString()),
        )
    }
}

/** One row as the v5 tidy-up reads it. */
data class TidyRow(val id: Long, val category: String, val text: String, val source: String, val at: Long)

object MemoryTidy {
    private fun norm(text: String) = text.lowercase().replace(Regex("[^\\p{L}\\p{N}]+"), " ").trim()

    /** Ids to mark superseded: every exact repeat but one per (category, text). cfg's copy wins, then the oldest. */
    fun repeats(rows: List<TidyRow>): List<Long> = rows.groupBy { it.category to norm(it.text) }.values
        .filter { it.size > 1 }
        .flatMap { same ->
            val keep = same.sortedWith(compareBy<TidyRow> { if (it.source == MemoryItem.SOURCE_CFG) 0 else 1 }.thenBy { it.at }.thenBy { it.id }).first()
            same.filter { it.id != keep.id }.map { it.id }
        }
}
