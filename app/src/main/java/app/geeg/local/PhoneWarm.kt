package app.geeg.local

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch

/**
 * A background read of the chat's start by the phone model, so the first answer after Geeg starts
 * (or the laptop goes away) does not begin with a minute of reading. It always gives way: any real
 * request on the phone model stops it first, and what it read so far is kept for that request.
 */
object PhoneWarm {
    @Volatile private var job: Job? = null

    /** Starts [read] in [scope], replacing a warm-up still running. */
    fun start(scope: CoroutineScope, read: suspend () -> Unit): Job {
        job?.cancel()
        return scope.launch { read() }.also { job = it }
    }

    /** Stops a running warm-up and waits until the model is free. Called before every real answer. */
    suspend fun stop() {
        job?.let { if (it.isActive) it.cancelAndJoin() }
        job = null
    }

    /**
     * Warm whenever the phone model may answer: its file is on the phone and no call is setting up
     * (the call warms its own prompt). Not only when the laptop is away: short chat like "hi" is
     * answered on the phone even with the laptop linked (65 s cold on the N30, Dec 15).
     */
    fun worthIt(modelOnPhone: Boolean, inCall: Boolean): Boolean = modelOnPhone && !inCall

    /** Stands in for cfg's next message, so everything before it can be read now. */
    const val NEXT = "…"
}
