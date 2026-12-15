package app.geeg.call

import android.util.Log

/** Call timings and problems in logcat under the tag "GeegCall", read with `adb logcat -s GeegCall`. */
object CallLog {
    private const val TAG = "GeegCall"

    fun info(message: String) {
        runCatching { Log.i(TAG, message) }
    }

    fun problem(message: String, error: Throwable? = null) {
        runCatching { Log.e(TAG, message, error) }
    }

    /** Milliseconds since [startNanos], for timing lines. */
    fun since(startNanos: Long): Long = (System.nanoTime() - startNanos) / 1_000_000
}
