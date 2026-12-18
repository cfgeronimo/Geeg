package app.geeg.dot

/**
 * Larger work done on the phone itself, when no laptop is linked: the conductor starts it in the
 * background, shows its progress and tells cfg when it is back, as it does for a laptop job.
 */
interface PhoneWork {
    /** True when the phone can take such a job now (a model strong enough for it is set up and switched on). */
    suspend fun ready(): Boolean

    /**
     * True when [said] is a job for this worker that the conductor's own rules do not see as one: a
     * task inside an app ("open Chrome and search for …"), which only the worker can tell, as it knows
     * the apps on the phone.
     */
    suspend fun takes(said: String): Boolean = false

    /**
     * Does [task], saying what it is at through [progress]. [ask] puts a yes-or-no question to cfg
     * and waits for his answer (true = yes; no answer in time = no). Null when it could not be done.
     */
    suspend fun run(task: String, progress: (String) -> Unit, ask: suspend (String) -> Boolean = { false }): Result?

    /**
     * [text] is the whole result, [spoken] the short version said aloud, [link] the page cfg may
     * want to open next, [by] the model that wrote it.
     */
    data class Result(val text: String, val spoken: String? = null, val link: String? = null, val by: String? = null)
}
