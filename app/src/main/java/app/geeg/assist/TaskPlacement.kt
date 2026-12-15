package app.geeg.assist

/**
 * Decides where a task runs: on the phone, on the laptop, a lighter version on the phone, or queued
 * for when the laptop is back. Sits beside the model router (`RoutePolicy.PhoneFirst`), which picks
 * a model; this picks the machine for the whole job, including non-model jobs like builds.
 *
 * Rules (SPEC.md "Task routing rules"):
 * - Phone: quick answers, phone controls, opening apps, small scripts (Termux), offline work.
 * - Laptop: coding and app builds, big-model thinking, long research, media-server jobs.
 * - Laptop unreachable: builds and media jobs are queued (or Wake-on-LAN once); thinking and research
 *   get a lighter phone version with a note, and cfg may queue the full one.
 * - Low battery (under 20%, not charging) sends heavy phone work to the laptop when it is reachable.
 * - What [RoutingMemory] learned from cfg's corrections overrides the defaults.
 * - Placement never changes what needs a yes: that is [RiskyAction] and the tiers.
 */
object TaskPlacement {

    enum class Job(val heavy: Boolean) {
        QUICK_ANSWER(false), PHONE_CONTROL(false), OPEN_APP(false), SMALL_SCRIPT(false), OFFLINE(false),
        CODE_OR_BUILD(true), BIG_THINKING(true), LONG_RESEARCH(true), MEDIA_SERVER(true),
    }

    enum class Where { PHONE, LAPTOP, PHONE_LIGHT, QUEUE_FOR_LAPTOP }

    data class Context(
        val laptopReachable: Boolean,
        val onHomeWifi: Boolean,
        val batteryPercent: Int = 100,
        val charging: Boolean = false,
        /** cfg, 2026-12-15: phone only for now; the laptop is added later. Nothing is sent or queued for it. */
        val phoneOnly: Boolean = true,
    ) {
        val laptopUsable get() = laptopReachable && onHomeWifi
        val lowBattery get() = batteryPercent < LOW_BATTERY && !charging
    }

    data class Placement(val job: Job, val where: Where, val note: String, val tryWakeOnLan: Boolean = false)

    const val LOW_BATTERY = 20

    private val rules: List<Pair<Job, Regex>> = listOf(
        Job.MEDIA_SERVER to """\b(jellyfin|movie|film|tv|episode|media server|homehub|adguard)\b""",
        Job.CODE_OR_BUILD to """\b(build|compile|apk|app|code|coding|program|refactor|debug|repo|git|pull request|deploy|claude code)\b""",
        Job.LONG_RESEARCH to """\b(research|deep dive|compare .* and|report on|look into|find everything|summari[sz]e (this|these|the) (pdf|document|book|article)s?)\b""",
        Job.SMALL_SCRIPT to """\b(script|termux|shell|rename (my|the) files|batch)\b""",
        Job.OPEN_APP to """\b(open|launch|start|close)\s+\w+""",
        Job.PHONE_CONTROL to """\b(wi-?fi|bluetooth|brightness|volume|flashlight|torch|alarm|timer|do not disturb|airplane|battery)\b""",
        Job.BIG_THINKING to """\b(plan|strategy|essay|in detail|step by step|think (it )?through|analy[sz]e|pros and cons)\b""",
    ).map { (job, p) -> job to Regex(p, RegexOption.IGNORE_CASE) }

    fun classify(request: String, offline: Boolean = false): Job {
        if (offline) return Job.OFFLINE
        val r = request.trim()
        // "make an app" is a build; "open the app" is opening an app.
        if (Regex("""^(open|launch|start|close)\b""", RegexOption.IGNORE_CASE).containsMatchIn(r) &&
            !Regex("""\b(build|compile)\b""", RegexOption.IGNORE_CASE).containsMatchIn(r)) return Job.OPEN_APP
        return rules.firstOrNull { it.second.containsMatchIn(r) }?.first ?: Job.QUICK_ANSWER
    }

    fun place(job: Job, ctx: Context, memory: RoutingMemory? = null): Placement {
        if (ctx.phoneOnly) {
            return if (job.heavy) {
                Placement(job, Where.PHONE_LIGHT, "Doing what the phone can; the laptop isn't set up for Geeg yet.")
            } else {
                Placement(job, Where.PHONE, "on the phone")
            }
        }
        val learned = memory?.preferred(job)
        val wantsLaptop = when {
            learned != null -> learned == Where.LAPTOP
            job.heavy -> true
            job == Job.SMALL_SCRIPT || job == Job.QUICK_ANSWER -> ctx.lowBattery && ctx.laptopUsable
            else -> false
        }
        if (!wantsLaptop || job == Job.OFFLINE) return Placement(job, Where.PHONE, "on the phone")
        if (ctx.laptopUsable) return Placement(job, Where.LAPTOP, "on the laptop")
        return when (job) {
            Job.CODE_OR_BUILD -> Placement(job, Where.QUEUE_FOR_LAPTOP, "The laptop's off, so I'll start it when it's back.", tryWakeOnLan = ctx.onHomeWifi)
            Job.MEDIA_SERVER -> Placement(job, Where.QUEUE_FOR_LAPTOP, "The laptop's off. Trying to wake it.", tryWakeOnLan = ctx.onHomeWifi)
            Job.BIG_THINKING, Job.LONG_RESEARCH ->
                Placement(job, Where.PHONE_LIGHT, "Short version from the phone; say \"do the full one later\" to queue it for the laptop.")
            else -> Placement(job, Where.PHONE, "on the phone")
        }
    }
}

/**
 * Learns where cfg wants each kind of job. "Do that on the laptop" / "do it on the phone" count
 * double; a job that failed or timed out on one machine counts toward the other. Two net votes
 * flip the default; votes can be cleared from the "what I learned" view.
 */
class RoutingMemory {
    private val votes = HashMap<TaskPlacement.Job, Int>() // + laptop, - phone

    fun corrected(job: TaskPlacement.Job, to: TaskPlacement.Where) = add(job, if (to == TaskPlacement.Where.LAPTOP) 2 else -2)

    fun failedOn(job: TaskPlacement.Job, on: TaskPlacement.Where) =
        add(job, if (on == TaskPlacement.Where.LAPTOP) -1 else 1)

    fun preferred(job: TaskPlacement.Job): TaskPlacement.Where? {
        val v = votes[job] ?: 0
        return when {
            v >= FLIP -> TaskPlacement.Where.LAPTOP
            v <= -FLIP -> TaskPlacement.Where.PHONE
            else -> null
        }
    }

    fun clear() = votes.clear()

    private fun add(job: TaskPlacement.Job, n: Int) {
        votes[job] = ((votes[job] ?: 0) + n).coerceIn(-MAX, MAX)
    }

    companion object {
        const val FLIP = 2
        const val MAX = 6
    }
}

/**
 * Tasks waiting for the laptop. Run oldest first when it is back; dropped after a day (cfg is told);
 * a risky task asks for a fresh yes when it runs, whatever was said earlier.
 */
class LaptopQueue(private val now: () -> Long = System::currentTimeMillis) {
    data class Pending(val request: String, val job: TaskPlacement.Job, val queuedAt: Long)
    data class Drain(val run: List<Pending>, val askFirst: List<Pending>, val expired: List<Pending>)

    private val items = ArrayList<Pending>()
    val size get() = items.size

    fun add(request: String, job: TaskPlacement.Job) {
        if (items.none { AnswerCache.key(it.request) == AnswerCache.key(request) }) items += Pending(request, job, now())
    }

    /** Call when the laptop is reachable again. Empties the queue. */
    fun drain(): Drain {
        val (expired, live) = items.partition { now() - it.queuedAt > MAX_AGE }
        items.clear()
        val (risky, safe) = live.partition { RiskyAction.needsConfirm(it.request) }
        return Drain(safe, risky, expired)
    }

    companion object {
        const val MAX_AGE = 24L * 60 * 60 * 1000
    }
}
