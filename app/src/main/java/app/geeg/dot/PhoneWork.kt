package app.geeg.dot

/**
 * Larger work done on the phone itself, when no laptop is linked: the conductor starts it in the
 * background, shows its progress and tells cfg when it is back, as it does for a laptop job.
 */
interface PhoneWork {
    /** True when the phone can take such a job now (a model strong enough for it is set up and switched on). */
    suspend fun ready(): Boolean

    /** Does [task], saying what it is at through [progress]. Null when it could not be done. */
    suspend fun run(task: String, progress: (String) -> Unit): Result?

    /**
     * [text] is the whole result, [spoken] the short version said aloud, [link] the page cfg may
     * want to open next, [by] the model that wrote it.
     */
    data class Result(val text: String, val spoken: String? = null, val link: String? = null, val by: String? = null)
}
