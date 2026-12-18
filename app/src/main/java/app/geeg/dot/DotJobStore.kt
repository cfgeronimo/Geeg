package app.geeg.dot

import java.io.File
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json

/**
 * The laptop's jobs as the phone knows them, newest first, kept in one small JSON file in the app's
 * private storage so they are still there after a restart (the laptop keeps the work itself).
 * At most [max] are kept: the oldest finished ones go first, open work never.
 */
class DotJobStore(private val file: File? = null, private val max: Int = 30) {
    private val lock = Any()
    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }
    private val _jobs = MutableStateFlow(load())

    val jobs: StateFlow<List<DotJob>> = _jobs.asStateFlow()

    fun get(id: String): DotJob? = _jobs.value.firstOrNull { it.id == id }

    /** Adds [job], or replaces the one with the same id. */
    fun put(job: DotJob) = synchronized(lock) {
        save(_jobs.value.filterNot { it.id == job.id } + job)
    }

    /** Changes the job [id] and returns it as changed; null when there is no such job. */
    fun update(id: String, change: (DotJob) -> DotJob): DotJob? = synchronized(lock) {
        val old = get(id) ?: return null
        val new = change(old).copy(id = old.id)
        save(_jobs.value.map { if (it.id == id) new else it })
        new
    }

    fun remove(id: String) = synchronized(lock) {
        save(_jobs.value.filterNot { it.id == id })
    }

    private fun save(all: List<DotJob>) {
        var kept = all.sortedByDescending { it.startedAt }
        while (kept.size > max) {
            val oldestFinished = kept.lastOrNull { !it.open } ?: break
            kept = kept - oldestFinished
        }
        _jobs.value = kept
        val target = file ?: return
        runCatching {
            target.parentFile?.mkdirs()
            val temp = File(target.parentFile, target.name + ".tmp")
            temp.writeText(json.encodeToString(ListSerializer(DotJob.serializer()), kept))
            // Written beside the file and moved over it, so a cut-off write never leaves half a list.
            if (!temp.renameTo(target)) {
                target.writeText(temp.readText())
                temp.delete()
            }
        }
    }

    private fun load(): List<DotJob> {
        val source = file?.takeIf { it.isFile } ?: return emptyList()
        return runCatching { json.decodeFromString(ListSerializer(DotJob.serializer()), source.readText()) }
            .getOrDefault(emptyList())
            .sortedByDescending { it.startedAt }
    }
}
