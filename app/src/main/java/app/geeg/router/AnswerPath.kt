package app.geeg.router

/**
 * How each answer was reached, for "first-try right" in test reports: an answer is first-try when the
 * first pass gave it, with no deeper look again and no hand-off away from the phone that was asked.
 * A code self-check that corrected a sum is noted separately (it is a fix, not a retry).
 * Read and cleared by the farm replay and the live checks, like ToolActions.
 */
object AnswerPath {
    data class Turn(val retried: Boolean, val handedOff: Boolean, val selfFixed: Boolean, val toolFailed: Boolean = false) {
        val firstTry: Boolean get() = !retried && !handedOff && !toolFailed
    }

    private val turns = ArrayList<Turn>()
    private var toolFailedSinceLast = false

    /** A tool failed while this answer was being made (it counts against first-try). */
    @Synchronized
    fun toolFailed() { toolFailedSinceLast = true }

    @Synchronized
    fun record(retried: Boolean, handedOff: Boolean, selfFixed: Boolean) {
        val turn = Turn(retried, handedOff, selfFixed, toolFailedSinceLast)
        toolFailedSinceLast = false
        turns += turn
        // Live checks on the N30 read this line with `adb logcat -s GeegAnswerPath` (flags only, no text).
        runCatching { android.util.Log.i("GeegAnswerPath", "first_try=${turn.firstTry} retried=$retried handed_off=$handedOff self_fixed=$selfFixed tool_failed=${turn.toolFailed}") }
        if (turns.size > 200) turns.removeAt(0)
    }

    /** Everything recorded since the last call, and clears it. */
    @Synchronized
    fun take(): List<Turn> = turns.toList().also { turns.clear(); toolFailedSinceLast = false }
}
