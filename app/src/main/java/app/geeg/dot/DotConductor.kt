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
    /** Does larger jobs on the phone itself while no laptop is linked; null = the phone's model answers in the turn, as before. */
    private val phone: PhoneWork? = null,
    /** Opens a web page on the phone; false when it could not. */
    private val open: (String) -> Boolean = { false },
    /** Which model service does the larger jobs, changed by saying so; null where there is no such choice. */
    private val brains: BrainSwap? = null,
) {
    private val _finished = MutableSharedFlow<DotJob>(extraBufferCapacity = 16)

    /** Each job as it comes back (done or failed), once, for the call or a notification to announce. */
    val finished: SharedFlow<DotJob> = _finished

    private val _asking = MutableSharedFlow<DotJob>(extraBufferCapacity = 16)

    /** A phone job that has stopped to ask cfg something ([DotJob.ask]), for the call or a notification to put to him. */
    val asking: SharedFlow<DotJob> = _asking

    /** cfg's answer to the question each waiting phone job asked. */
    private val answers = java.util.concurrent.ConcurrentHashMap<String, kotlinx.coroutines.CompletableDeferred<Boolean>>()

    /** A phone job's question to cfg: the job waits (as a laptop job held for a yes does), up to [ASK_WAIT_MS]. */
    private suspend fun askCfg(id: String, question: String): Boolean {
        val answer = kotlinx.coroutines.CompletableDeferred<Boolean>()
        answers[id] = answer
        val waiting = store.update(id) { if (it.state == DotJob.State.WORKING) it.copy(state = DotJob.State.WAITING_FOR_YES, ask = question, updatedAt = now()) else it }
        if (waiting?.state != DotJob.State.WAITING_FOR_YES) return false
        _asking.tryEmit(waiting)
        val yes = try {
            kotlinx.coroutines.withTimeoutOrNull(ASK_WAIT_MS) { answer.await() } ?: false
        } finally {
            answers.remove(id)
            store.update(id) { if (it.state == DotJob.State.WAITING_FOR_YES) it.copy(state = DotJob.State.WORKING, ask = null, updatedAt = now()) else it }
        }
        return yes
    }

    private val watching = java.util.Collections.synchronizedSet(HashSet<String>())
    private var acks = 0

    /** The jobs the phone is doing itself, so a cancel can stop them. */
    private val onPhone = java.util.concurrent.ConcurrentHashMap<String, kotlinx.coroutines.Job>()

    /** The page cfg was asked about buying from, and when: a yes within a minute opens it. */
    @Volatile private var buying: Pair<String, Long>? = null

    private suspend fun scene(): Conductor.Scene {
        val jobs = store.jobs.value
        val t = now()
        return Conductor.Scene(
            open = jobs.any { it.open },
            recent = jobs.any { !it.open && it.state != DotJob.State.CANCELLED && (!it.told || t - it.updatedAt < RECENT_MS) },
            justStarted = jobs.any { it.state == DotJob.State.WORKING && t - it.startedAt < JUST_STARTED_MS },
            justTold = lastTold() != null,
            waiting = waitingJob() != null,
            worker = !linked() && phone?.let { runCatching { it.ready() }.getOrDefault(false) } == true,
            link = linkJob() != null,
            buying = askedToBuy() != null,
        )
    }

    /** The newest result of the last hour that points to a page. */
    private fun linkJob(): DotJob? =
        store.jobs.value.firstOrNull { it.state == DotJob.State.DONE && !it.link.isNullOrBlank() && now() - it.updatedAt < RECENT_MS }

    /** The page Geegee asked "go ahead?" about, while that question is still open. */
    private fun askedToBuy(): String? = buying?.takeIf { now() - it.second < CONFIRM_MS }?.first

    /** The job still inside its window for a spoken yes or no. After that only the card answers it. */
    private fun waitingJob(): DotJob? =
        // A phone job asks in the middle of its work, so its minute starts when it asked.
        store.jobs.value.firstOrNull { it.state == DotJob.State.WAITING_FOR_YES && now() - (if (it.onPhone) it.updatedAt else it.startedAt) < CONFIRM_MS }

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
        Conductor.Intent.Yes -> askedToBuy()?.let { Turn.Said(buy(it)) } ?: waitingJob()?.let { Turn.Said(approve(it.id)) } ?: Turn.Pass
        Conductor.Intent.No -> askedToBuy()?.let { buying = null; Turn.Said("Okay, I won't.") } ?: waitingJob()?.let { Turn.Said(deny(it.id)) } ?: Turn.Pass
        Conductor.Intent.OpenLink -> linkJob()?.link?.let { Turn.Said(if (open(it)) "Opening it." else "I couldn't open that page.") } ?: Turn.Pass
        Conductor.Intent.Buy -> linkJob()?.link?.let { link ->
            // A purchase is cfg's own to confirm (house rule 5): Geegee only ever takes him to the page.
            buying = link to now()
            Turn.Said("That takes you to ${host(link)} to buy it. I'll open the page; nothing is paid until you confirm the order there yourself. Go ahead?")
        } ?: Turn.Pass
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
        is Conductor.Intent.Brain -> brains?.let { if (intent.name == null) it.next() else it.use(intent.name) }?.let { Turn.Said(it) } ?: Turn.Pass
        Conductor.Intent.NextModel -> brains?.nextModel()?.let { Turn.Said(it) } ?: Turn.Pass
        Conductor.Intent.WhichBrain -> brains?.which()?.let { Turn.Said(it) } ?: Turn.Pass
        is Conductor.Intent.Delegate, Conductor.Intent.Chat -> Turn.Pass
    }

    /** Hands [said] to the laptop (or, on its own, to the phone's worker) when it is work for it. [Turn.Pass] when it is not. */
    suspend fun delegate(said: String): Turn {
        val worker = phone?.takeIf { !linked() && runCatching { it.ready() }.getOrDefault(false) }
        // A task inside an app is the worker's to recognise: it knows which apps are on the phone.
        if (worker != null && runCatching { worker.takes(said) }.getOrDefault(false)) return startOnPhone(worker, said.trim(), lead = null)
        val intent = Conductor.intent(said, Conductor.Scene(worker = worker != null), learned = learned::prefers)
        return if (intent is Conductor.Intent.Delegate) start(intent.task, intent.named) else Turn.Pass
    }

    /** cfg's yes to buying: the page is opened, and that is all. */
    private fun buy(link: String): String {
        buying = null
        return if (open(link)) "It's open. Tell me what to tap, and I'll ask before anything that pays." else "I couldn't open that page."
    }

    private fun host(url: String): String = runCatching { java.net.URI(url).host.orEmpty().removePrefix("www.") }.getOrDefault("").ifEmpty { "the shop" }

    /**
     * No laptop: the phone does the job itself, in the background, when it has a worker for it.
     * It is kept and talked about like a laptop job; its id starts with "p".
     */
    private fun startOnPhone(worker: PhoneWork, task: String, lead: String?): Turn {
        val t = now()
        val id = "p$t"
        store.put(DotJob(id = id, task = task, state = DotJob.State.WORKING, progress = "Starting", startedAt = t))
        onPhone[id] = scope.launch {
            val result = try {
                worker.run(
                    task,
                    progress = { step -> store.update(id) { if (it.state == DotJob.State.WORKING) it.copy(progress = step, updatedAt = now()) else it } },
                    ask = { question -> askCfg(id, question) },
                )
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                null
            }
            finish(id) { job ->
                when {
                    job.state != DotJob.State.WORKING -> job
                    result == null -> job.copy(state = DotJob.State.FAILED, error = "I couldn't finish it", updatedAt = now())
                    else -> job.copy(
                        state = DotJob.State.DONE, progress = "Done", text = result.text, spoken = result.spoken, link = result.link, by = result.by, updatedAt = now(),
                    )
                }
            }
        }.also { job -> job.invokeOnCompletion { onPhone.remove(id) } }
        val ack = Conductor.PHONE_ACKS[acks++ % Conductor.PHONE_ACKS.size]
        return Turn.Said(if (lead == null) ack else "$lead $ack")
    }

    /** [named]: cfg said "the laptop" himself, so he hears it when there is none. */
    private suspend fun start(task: String, named: Boolean): Turn {
        if (!linked()) {
            phone?.takeIf { runCatching { it.ready() }.getOrDefault(false) }?.let { worker ->
                return startOnPhone(worker, task, lead = if (named) "The laptop isn't linked yet, so I'm doing this one myself." else null)
            }
            // On its own Geegee simply answers: no laptop is mentioned unless cfg asked for it.
            return if (named) Turn.Lead("The laptop isn't linked yet, so I'll take this one myself.", doNow = task) else Turn.Own(task)
        }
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
                Turn.Said(Conductor.neat("That one would send, delete or change something, so I need your yes first: ${Conductor.phrase(task)}. Should I go ahead?"))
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
        if (job.onPhone) return if (answers[id]?.complete(true) == true) "Okay, going on." else "There's nothing waiting for a yes."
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
        val held = store.get(id)?.takeIf { it.state == DotJob.State.WAITING_FOR_YES } ?: return "There's nothing waiting for a yes."
        if (held.onPhone) return if (answers[id]?.complete(false) == true) "Okay, I won't." else "There's nothing waiting for a yes."
        laptop.cancel(id)
        store.update(id) { it.copy(state = DotJob.State.CANCELLED, updatedAt = now(), told = true) }
        return "Okay, I dropped it."
    }

    /** Stops one job from the screen. */
    suspend fun cancel(id: String): String {
        val job = store.get(id)?.takeIf { it.open } ?: return "That one isn't running."
        val reached = if (job.onPhone) true.also { onPhone[id]?.cancel() } else laptop.cancel(id)
        store.update(id) { it.copy(state = DotJob.State.CANCELLED, updatedAt = now(), told = true) }
        return Conductor.neat(if (reached) "Okay, I stopped ${Conductor.phrase(job.task)}." else "I dropped ${Conductor.phrase(job.task)} here, but I couldn't reach the laptop to stop it there.")
    }

    private suspend fun cancelSpoken(all: Boolean): Turn {
        val open = store.jobs.value.filter { it.open }
        if (open.isEmpty()) return Turn.Said("Nothing's running right now.")
        if (!all) return Turn.Said(cancel(open.first().id))
        open.forEach { cancel(it.id) }
        return Turn.Said(Conductor.neat(if (open.size == 1) "Okay, I stopped ${Conductor.phrase(open[0].task)}." else "Okay, I stopped all ${open.size}."))
    }

    /** "What did you find?": the newest result cfg hasn't heard; else whether it is still out; else more of the last one. */
    private fun result(): Turn {
        val jobs = store.jobs.value
        jobs.firstOrNull { (it.state == DotJob.State.DONE || it.state == DotJob.State.FAILED) && !it.told }?.let { back ->
            told(back.id, aloud = true)
            return Turn.Said(Conductor.done(back))
        }
        val newest = jobs.firstOrNull { it.state != DotJob.State.CANCELLED } ?: return Turn.Pass
        return when {
            newest.open -> Turn.Said("It's not back yet. " + Conductor.status(jobs, now()))
            // A result that came with a short version is said short the first time it is said at all (it may
            // only have been seen on screen); asked again, the longer part follows.
            newest.state == DotJob.State.DONE && !newest.spoken.isNullOrBlank() && saidShort.add(newest.id) -> Turn.Said(Conductor.done(newest)).also { told(newest.id) }
            newest.state == DotJob.State.DONE -> Turn.Said(Conductor.more(newest)).also { told(newest.id) }
            else -> Turn.Said(Conductor.done(newest))
        }
    }

    /** "No, just answer it": the job just started is stopped, and that kind of request stays on the phone from now on. */
    private suspend fun takeBack(): Turn {
        val job = store.jobs.value.firstOrNull { it.state == DotJob.State.WORKING && now() - it.startedAt < JUST_STARTED_MS } ?: return Turn.Pass
        if (job.onPhone) onPhone[job.id]?.cancel() else laptop.cancel(job.id)
        store.update(job.id) { it.copy(state = DotJob.State.CANCELLED, updatedAt = now(), told = true) }
        learned.corrected(job.task, toLaptop = false)
        return Turn.Lead("Okay, I took that back from the laptop.", doNow = job.task)
    }

    /** cfg's verdict on a result: kept with the job and sent to the laptop, which learns from it. */
    suspend fun rate(id: String, good: Boolean): String {
        val job = store.get(id)?.takeIf { !it.open } ?: return "There's no result to rate."
        if (job.onPhone) {
            store.update(id) { it.copy(rated = good) }
            return if (good) "Thanks, noted." else "Got it, noted."
        }
        val reached = laptop.feedback(job.id, good)
        store.update(id) { it.copy(rated = good) }
        return when {
            !reached -> "Noted here. I couldn't reach the laptop to pass it on."
            good -> "Thanks. I've told the laptop that one was good."
            else -> "Got it. I've told the laptop that one missed."
        }
    }

    /** The results whose short version has been said aloud (in this run of the app). */
    private val saidShort = java.util.Collections.synchronizedSet(HashSet<String>())

    /** cfg heard or opened the result of [id]. [aloud]: its short version was spoken, not only shown. */
    fun told(id: String, aloud: Boolean = false) {
        if (aloud) saidShort.add(id)
        store.update(id) { if (it.told) it else it.copy(told = true, updatedAt = now()) }
    }

    /** Watches every job that is still out. Called when the app starts. */
    fun resume() {
        store.jobs.value.filter { it.state == DotJob.State.WORKING }.forEach { job ->
            if (!job.onPhone) {
                watch(job.id)
            } else if (!onPhone.containsKey(job.id)) {
                // The phone's own work does not outlive the app: said plainly instead of "working" for ever.
                finish(job.id) { it.copy(state = DotJob.State.FAILED, error = "the app was closed before I finished", updatedAt = now()) }
            }
        }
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

        /** A phone job's question waits this long for an answer on the card; then it is a no. */
        const val ASK_WAIT_MS = 5 * 60 * 1000L

        /** As for the phone tools: a spoken yes counts for a minute; silence or a mishearing is a no. */
        const val CONFIRM_MS = 60_000L
        const val JUST_STARTED_MS = 60_000L
        const val JUST_TOLD_MS = 120_000L
        const val RECENT_MS = 60 * 60 * 1000L
        val DONE_STATES = setOf("completed", "done")
    }
}
