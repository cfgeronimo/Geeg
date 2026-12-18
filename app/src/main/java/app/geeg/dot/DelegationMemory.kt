package app.geeg.dot

import java.io.File

/**
 * What cfg taught Geegee about where a kind of request goes. "Do that on the laptop" after an
 * answer, or "no, just answer it" after a hand-off, counts double for the request's first word
 * ([Conductor.key]); a net two votes set the preference, and the opposite correction takes it back.
 * Kept as `word<TAB>votes` lines in the app's private storage. [clear] forgets all of it.
 */
class DelegationMemory(private val file: File? = null) {
    private val votes = HashMap<String, Int>()

    init {
        runCatching {
            file?.takeIf { it.isFile }?.forEachLine { line ->
                val (word, n) = line.split('\t').takeIf { it.size == 2 } ?: return@forEachLine
                n.trim().toIntOrNull()?.let { votes[word.trim()] = it }
            }
        }
    }

    /** True = the laptop, false = answer on the phone, null = nothing learned for this kind of request. */
    @Synchronized
    fun prefers(request: String): Boolean? {
        val v = votes[Conductor.key(request) ?: return null] ?: return null
        return when {
            v >= FLIP -> true
            v <= -FLIP -> false
            else -> null
        }
    }

    /** cfg corrected where [request] went. */
    @Synchronized
    fun corrected(request: String, toLaptop: Boolean) {
        val key = Conductor.key(request) ?: return
        val v = (votes[key] ?: 0) + if (toLaptop) CORRECTION else -CORRECTION
        if (v == 0) votes.remove(key) else votes[key] = v.coerceIn(-MAX, MAX)
        save()
    }

    @Synchronized
    fun clear() {
        votes.clear()
        save()
    }

    /** What was learned, for the "what I learned" view: word to true (laptop) or false (phone). */
    @Synchronized
    fun all(): Map<String, Boolean> = votes.filterValues { it >= FLIP || it <= -FLIP }.mapValues { it.value > 0 }

    private fun save() {
        val target = file ?: return
        runCatching {
            target.parentFile?.mkdirs()
            target.writeText(votes.entries.sortedBy { it.key }.joinToString("") { "${it.key}\t${it.value}\n" })
        }
    }

    private companion object {
        const val CORRECTION = 2
        const val FLIP = 2
        const val MAX = 6
    }
}
