package app.geeg.dot

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.launch

/**
 * The conductor: starts the laptop on work cfg hands off, watches each job until it comes back,
 * and answers the questions about that work by code ([Conductor] holds the rules and the wording).
 * A job the laptop holds for a yes is asked about on the phone; cfg's yes sends it again unheld,
 * his no drops it. What cfg corrects ("do that on the laptop", "no, just answer it") is remembered
 * in [learned], and his verdict on a result goes to the laptop's own learner.
 *
 * [linked] is false while hand-off is off or no laptop link is saved. [scope] outlives the screen
 * (the app's own), so a job keeps being watched while cfg is elsewhere in the app.
 */
class DotConductor(
    private val laptop: LaptopJobs,
    private val store: DotJobStore,
    private val scope: CoroutineScope,
    private val linked: () -> Boolean = { true },
    private val learned: DelegationMemory = DelegationMemory(),
    private val now: () -> Long = System::currentTimeMillis,
) {
    private val _finished = MutableSharedFlow<DotJob>(extraBufferCapacity = 16)

    /** Each job as it comes back (done or failed), once, for the call or a notification to announce. */
    val finished: SharedFlow<DotJob> = _finished

    private val watching = java.util.Collections.synchronizedSet(HashSet<String>())
    private var acks = 0

    private fun scene(): Conductor.Scene {
        val jobs = store.jobs.value
        val t = now()
        return Conductor.Scene(
            open = jobs.any { it.open },
            recent = jobs.any { !it.open && it.state != DotJob.State.CANCELLED && (!it.told || t - it.updatedAt < RECENT_MS) },
            justStarted = jobs.any { it.state == DotJob.State.WORKING && t - it.startedAt < JUST_STARTED_MS },
            justTold = lastTold() != null,
            waiting = waitingJob() != null,
        )
    }

    /** The job still inside its window for a spoken yes or no. After that only the card answers it. */
    private fun waitingJob(): DotJob? =
        store.jobs.value.firstOrNull { it.state == DotJob.State.WAITING_FOR_YES && now() - it.startedAt < CONFIRM_MS }

    /** The result cfg just heard and has not rated. */
    private fun lastTold(): DotJob? =
        store.jobs.value.firstOrNull { it.state == DotJob.State.DONE && it.told && it.rated == null && now() - it.updatedAt < JUST_TOLD_MS }

    /**
     * Status, cancel, result, a yes or no to a waiting job, feedback, and the two corrections.
     * [previous] is what cfg asked before this turn (for "do that on the laptop"). [Turn.Pass] when
     * [said] is none of these.
     */
    suspend fun command(said: String, previous: String? = null): Turn = when (val intent = Conductor.intent(said, scene())) {
        Conductor.Intent.Status -> Turn.Said(Conductor.status(store.jobs.value, now()))
        is Conductor.Intent.Cancel -> cancelSpoken(intent.all)
        Conductor.Intent.Result -> result()
        Conductor.Intent.Yes -> waitingJob()?.let { Turn.Said(approve(it.id)) } ?: Turn.Pass
        Conductor.Intent.No -> waitingJob()?.let { Turn.Said(deny(it.id)) } ?: Turn.Pass
        is Conductor.Intent.Feedback -> lastTold()?.let { Turn.Said(rate(it.id, intent.good)) } ?: Turn.Pass
        Conductor.Intent.Redo -> when {
            !linked() -> Turn.Said("The laptop isn't linked yet. Switch on Laptop hand-off in Settings and I can hand things over.")
            previous.isNullOrBlank() -> Turn.Said("Do what on the laptop? Tell me the job.")
            else -> {
                learned.corrected(previous, toLaptop = true)
                start(previous.trim(), named = true)
            }
        }
        Conductor.Intent.JustAnswer -> takeBack()
        is Conductor.Intent.Delegate, Conductor.Intent.Chat -> Turn.Pass
    }

    /** Hands [said] to the laptop when it is work for it. [Turn.Pass] when it is not. */
    suspend fun delegate(said: String): Turn {
        val intent = Conductor.intent(said, learned = learned::prefers)
        return if (intent is Conductor.Intent.Delegate) start(intent.task, intent.named) else Turn.Pass
    }

    /** [named]: cfg said "the laptop" himself, so he hears it when there is none. */
    private suspend fun start(task: String, named: Boolean): Turn {
        // On its own Geegee simply answers: no laptop is mentioned unless cfg asked for it.
        if (!linked()) return if (named) Turn.Lead("The laptop isn't linked yet, so I'll take this one myself.", doNow = task) else Turn.Own(task)
        val view = when (val started = laptop.start(task)) {
            is LaptopJobs.Started.Failed ->
                return Turn.Lead(
                    if (started.unreachable) "I can't reach the laptop right now, so here's my own quick take."
                    else "${started.why} I didn't hand that to the laptop, so here's my own quick take.",
                    doNow = task,
                )
            is LaptopJobs.Started.Ok -> started.view
        }
        val t = now()
        val job = DotJob(
            id = view.id, task = task, state = DotJob.State.WORKING, laptopState = view.state, progress = view.progress,
            startedAt = t, swarm = view.swarm == true, kind = view.kind,
        )
        return when {
            view.needsYes -> {
                store.put(job.copy(state = DotJob.State.WAITING_FOR_YES))
                Turn.Said("That one would send, delete or change something, so I need your yes first: ${Conductor.phrase(task)}. Should I go ahead?")
            }
            // The laptop answered at once (a ready answer, or it refused): said now, nothing to wait for.
            view.final -> {
                val ended = ended(job, view).copy(told = true)
                store.put(ended)
                Turn.Said(Conductor.done(ended))
            }
            else -> {
                store.put(job)
                watch(job.id)
                Turn.Said(Conductor.ACKS[acks++ % Conductor.ACKS.size])
            }
        }
    }

    /** cfg's yes to a held job: the held copy is dropped and the task goes again, unheld, as the laptop had decided. */
    suspend fun approve(id: String): String {
        val job = store.get(id)?.takeIf { it.state == DotJob.State.WAITING_FOR_YES } ?: return "There's nothing waiting for a yes."
        laptop.cancel(id)
        val view = when (val started = laptop.start(job.task, swarm = job.swarm, kind = job.kind)) {
            is LaptopJobs.Started.Failed -> return "${started.why} It's still waiting; say yes again when the laptop is back."
            is LaptopJobs.Started.Ok -> started.view
        }
        store.remove(id)
        val going = job.copy(id = view.id, state = DotJob.State.WORKING, laptopState = view.state, progress = view.progress, updatedAt = now())
        if (view.final) {
            val ended = ended(going, view).copy(told = true)
            store.put(ended)
            return Conductor.done(ended)
        }
        store.put(going)
        watch(going.id)
        return "Okay, it's going now. I'll tell you when it's back."
    }

    suspend fun deny(id: String): String {
        store.get(id)?.takeIf { it.state == DotJob.State.WAITING_FOR_YES } ?: return "There's nothing waiting for a yes."
        laptop.cancel(id)
        store.update(id) { it.copy(state = DotJob.State.CANCELLED, updatedAt = now(), told = true) }
        return "Okay, I dropped it."
    }

    /** Stops one job from the screen. */
    suspend fun cancel(id: String): String {
        val job = store.get(id)?.takeIf { it.open } ?: return "That one isn't running."
        val reached = laptop.cancel(id)
        store.update(id) { it.copy(state = DotJob.State.CANCELLED, updatedAt = now(), told = true) }
        return if (reached) "Okay, I stopped ${Conductor.phrase(job.task)}." else "I dropped ${Conductor.phrase(job.task)} here, but I couldn't reach the laptop to stop it there."
    }

    private suspend fun cancelSpoken(all: Boolean): Turn {
        val open = store.jobs.value.filter { it.open }
        if (open.isEmpty()) return Turn.Said("Nothing's running right now.")
        if (!all) return Turn.Said(cancel(open.first().id))
        open.forEach { cancel(it.id) }
        return Turn.Said(if (open.size == 1) "Okay, I stopped ${Conductor.phrase(open[0].task)}." else "Okay, I stopped all ${open.size}.")
    }

    /** "What did you find?": the newest result cfg hasn't heard; else whether it is still out; else more of the last one. */
    private fun result(): Turn {
        val jobs = store.jobs.value
        jobs.firstOrNull { (it.state == DotJob.State.DONE || it.state == DotJob.State.FAILED) && !it.told }?.let { back ->
            told(back.id)
            return Turn.Said(Conductor.done(back))
        }
        val newest = jobs.firstOrNull { it.state != DotJob.State.CANCELLED } ?: return Turn.Pass
        return when {
            newest.open -> Turn.Said("It's not back yet. " + Conductor.status(jobs, now()))
            newest.state == DotJob.State.DONE -> Turn.Said(Conductor.more(newest)).also { told(newest.id) }
            else -> Turn.Said(Conductor.done(newest))
        }
    }

    /** "No, just answer it": the job just started is stopped, and that kind of request stays on the phone from now on. */
    private suspend fun takeBack(): Turn {
        val job = store.jobs.value.firstOrNull { it.state == DotJob.State.WORKING && now() - it.startedAt < JUST_STARTED_MS } ?: return Turn.Pass
        laptop.cancel(job.id)
        store.update(job.id) { it.copy(state = DotJob.State.CANCELLED, updatedAt = now(), told = true) }
        learned.corrected(job.task, toLaptop = false)
        return Turn.Lead("Okay, I took that back from the laptop.", doNow = job.task)
    }

    /** cfg's verdict on a result: kept with the job and sent to the laptop, which learns from it. */
    suspend fun rate(id: String, good: Boolean): String {
        val job = store.get(id)?.takeIf { !it.open } ?: return "There's no result to rate."
        val reached = laptop.feedback(job.id, good)
        store.update(id) { it.copy(rated = good) }
        return when {
            !reached -> "Noted here. I couldn't reach the laptop to pass it on."
            good -> "Thanks. I've told the laptop that one was good."
            else -> "Got it. I've told the laptop that one missed."
        }
    }

    /** cfg heard or opened the result of [id]. */
    fun told(id: String) {
        store.update(id) { if (it.told) it else it.copy(told = true, updatedAt = now()) }
    }

    /** Watches every job that is still out. Called when the app starts. */
    fun resume() {
        store.jobs.value.filter { it.state == DotJob.State.WORKING }.forEach { watch(it.id) }
    }

    private fun ended(job: DotJob, view: LaptopJobs.View): DotJob {
        val state = when {
            view.text != null && view.error == null -> DotJob.State.DONE
            view.state == "cancelled" -> DotJob.State.CANCELLED
            view.text != null && view.state in DONE_STATES -> DotJob.State.DONE
            else -> DotJob.State.FAILED
        }
        return job.copy(state = state, laptopState = view.state, progress = view.progress, text = view.text, error = view.error, updatedAt = now())
    }

    private fun finish(id: String, change: (DotJob) -> DotJob) {
        val job = store.update(id, change) ?: return
        if (job.state == DotJob.State.DONE || job.state == DotJob.State.FAILED) _finished.tryEmit(job)
    }

    /** One loop per job: ask the laptop, which holds the answer until something changes, until the job ends. */
    private fun watch(id: String) {
        if (!watching.add(id)) return
        scope.launch {
            try {
                var misses = 0
                while (true) {
                    val job = store.get(id)?.takeIf { it.state == DotJob.State.WORKING } ?: break
                    when (val look = laptop.view(id, since = job.laptopState.ifBlank { null }, waitSeconds = WAIT_S)) {
                        LaptopJobs.Look.Gone -> {
                            finish(id) { it.copy(state = DotJob.State.FAILED, error = "the laptop no longer has that job", updatedAt = now()) }
                            break
                        }
                        LaptopJobs.Look.Unreachable -> {
                            // The laptop is asleep, away or restarting: the job is kept and asked about again, less and less often.
                            if (now() - job.updatedAt > LOST_MS) {
                                finish(id) { it.copy(state = DotJob.State.FAILED, error = "I lost touch with the laptop", updatedAt = now()) }
                                break
                            }
                            misses++
                            delay((RETRY_MS * misses).coerceAtMost(RETRY_MAX_MS))
                        }
                        is LaptopJobs.Look.Seen -> {
                            misses = 0
                            val view = look.view
                            if (view.final) {
                                finish(id) { ended(it, view) }
                                break
                            }
                            if (view.state != job.laptopState || view.progress != job.progress) {
                                store.update(id) { it.copy(laptopState = view.state, progress = view.progress, updatedAt = now()) }
                            }
                            delay(POLL_GAP_MS)
                        }
                    }
                }
            } finally {
                watching.remove(id)
            }
        }
    }

    private companion object {
        /** The laptop holds each look this long when nothing changes. */
        const val WAIT_S = 25
        const val POLL_GAP_MS = 1_000L
        const val RETRY_MS = 5_000L
        const val RETRY_MAX_MS = 60_000L

        /** A job with no word from the laptop for this long is given up. */
        const val LOST_MS = 6 * 60 * 60 * 1000L

        /** As for the phone tools: a spoken yes counts for a minute; silence or a mishearing is a no. */
        const val CONFIRM_MS = 60_000L
        const val JUST_STARTED_MS = 60_000L
        const val JUST_TOLD_MS = 120_000L
        const val RECENT_MS = 60 * 60 * 1000L
        val DONE_STATES = setOf("completed", "done")
    }
}
