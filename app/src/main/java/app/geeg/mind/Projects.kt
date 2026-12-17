package app.geeg.mind

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

data class Project(val id: Long, val name: String, val updatedAt: Long)
data class ProjectTask(val id: Long, val projectId: Long, val text: String, val done: Boolean, val updatedAt: Long)
data class Decision(val projectId: Long, val text: String, val at: Long)

/** Projects, their tasks and decisions: the phone's own record of ongoing work. */
interface ProjectStore {
    fun projects(): List<Project>
    fun addProject(name: String, at: Long): Project
    fun tasks(projectId: Long): List<ProjectTask>
    fun addTask(projectId: Long, text: String, at: Long): ProjectTask
    fun setDone(taskId: Long, done: Boolean, at: Long)
    fun decisions(projectId: Long): List<Decision>
    fun addDecision(projectId: Long, text: String, at: Long)
}

/** For tests and as a reference implementation. */
class MemoryProjects : ProjectStore {
    private val ps = mutableListOf<Project>()
    private val ts = mutableListOf<ProjectTask>()
    private val ds = mutableListOf<Decision>()
    private var next = 1L

    override fun projects() = ps.toList()
    override fun addProject(name: String, at: Long) = Project(next++, name, at).also { ps += it }
    override fun tasks(projectId: Long) = ts.filter { it.projectId == projectId }
    override fun addTask(projectId: Long, text: String, at: Long) = ProjectTask(next++, projectId, text, false, at).also {
        ts += it
        touch(projectId, at)
    }
    override fun setDone(taskId: Long, done: Boolean, at: Long) {
        val i = ts.indexOfFirst { it.id == taskId }.takeIf { it >= 0 } ?: return
        ts[i] = ts[i].copy(done = done, updatedAt = at)
        touch(ts[i].projectId, at)
    }
    override fun decisions(projectId: Long) = ds.filter { it.projectId == projectId }
    override fun addDecision(projectId: Long, text: String, at: Long) {
        ds += Decision(projectId, text, at)
        touch(projectId, at)
    }
    private fun touch(id: Long, at: Long) {
        val i = ps.indexOfFirst { it.id == id }
        if (i >= 0) ps[i] = ps[i].copy(updatedAt = at)
    }
}

/** SQLite on the phone, the authoritative store (cfg's spec). */
class SqliteProjects(context: Context) : SQLiteOpenHelper(context, "geeg_projects.db", null, 1), ProjectStore {
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE project (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, updated INTEGER NOT NULL)")
        db.execSQL("CREATE TABLE task (id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER NOT NULL, text TEXT NOT NULL, done INTEGER NOT NULL, updated INTEGER NOT NULL)")
        db.execSQL("CREATE TABLE decision (id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER NOT NULL, text TEXT NOT NULL, at INTEGER NOT NULL)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    override fun projects(): List<Project> = readableDatabase.rawQuery("SELECT id, name, updated FROM project", null).use { c ->
        buildList { while (c.moveToNext()) add(Project(c.getLong(0), c.getString(1), c.getLong(2))) }
    }

    override fun addProject(name: String, at: Long): Project {
        val id = writableDatabase.insert("project", null, ContentValues().apply { put("name", name); put("updated", at) })
        return Project(id, name, at)
    }

    override fun tasks(projectId: Long): List<ProjectTask> =
        readableDatabase.rawQuery("SELECT id, text, done, updated FROM task WHERE project = ? ORDER BY id", arrayOf(projectId.toString())).use { c ->
            buildList { while (c.moveToNext()) add(ProjectTask(c.getLong(0), projectId, c.getString(1), c.getInt(2) == 1, c.getLong(3))) }
        }

    override fun addTask(projectId: Long, text: String, at: Long): ProjectTask {
        val id = writableDatabase.insert("task", null, ContentValues().apply {
            put("project", projectId); put("text", text); put("done", 0); put("updated", at)
        })
        touch(projectId, at)
        return ProjectTask(id, projectId, text, false, at)
    }

    override fun setDone(taskId: Long, done: Boolean, at: Long) {
        writableDatabase.execSQL("UPDATE task SET done = ?, updated = ? WHERE id = ?", arrayOf<Any>(if (done) 1 else 0, at, taskId))
        writableDatabase.execSQL("UPDATE project SET updated = ? WHERE id = (SELECT project FROM task WHERE id = ?)", arrayOf<Any>(at, taskId))
    }

    override fun decisions(projectId: Long): List<Decision> =
        readableDatabase.rawQuery("SELECT text, at FROM decision WHERE project = ? ORDER BY id", arrayOf(projectId.toString())).use { c ->
            buildList { while (c.moveToNext()) add(Decision(projectId, c.getString(0), c.getLong(1))) }
        }

    override fun addDecision(projectId: Long, text: String, at: Long) {
        writableDatabase.insert("decision", null, ContentValues().apply { put("project", projectId); put("text", text); put("at", at) })
        touch(projectId, at)
    }

    private fun touch(id: Long, at: Long) =
        writableDatabase.execSQL("UPDATE project SET updated = ? WHERE id = ?", arrayOf<Any>(at, id))
}
