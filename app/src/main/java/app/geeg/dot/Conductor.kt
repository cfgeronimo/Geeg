package app.geeg.dot

/**
 * The conductor's rules (docs/COMMANDS.md section 21): what cfg's words mean for the laptop's work,
 * and how that work is said back. Code only, no model: a small phone model is not trusted to decide
 * what gets handed off, and these rules can be read, tested and changed.
 *
 * The shape follows the personal agents cfg compared Geegee with: a quick voice in front that
 * keeps talking, real work handed to a bigger machine behind it, and the result brought back into
 * the conversation when it is ready.
 */
object Conductor {

    /** What is going on with the laptop's work when cfg speaks; looser phrases only count in the right scene. */
    data class Scene(
        /** Something is running or waiting for a yes. */
        val open: Boolean = false,
        /** Something came back that cfg hasn't heard, or heard within the last hour. */
        val recent: Boolean = false,
        /** A job was started in the last minute. */
        val justStarted: Boolean = false,
        /** A result was read out in the last two minutes. */
        val justTold: Boolean = false,
        /** A job was held for cfg's yes in the last minute. */
        val waiting: Boolean = false,
        /** The phone can do larger jobs itself right now ([PhoneWork]): finding and shopping are jobs too. */
        val worker: Boolean = false,
        /** A result from the last hour points to a page that can be opened or bought from. */
        val link: Boolean = false,
        /** Geegee asked "go ahead?" about buying in the last minute. */
        val buying: Boolean = false,
    )

    sealed interface Intent {
        /** "What are you working on?" */
        data object Status : Intent

        /** "Cancel that" / "cancel everything". */
        data class Cancel(val all: Boolean) : Intent

        /** "What did you find?" */
        data object Result : Intent

        /** "Do that on the laptop": the request before this one goes to the laptop. */
        data object Redo : Intent

        /** "No, just answer it": the job just started is taken back. */
        data object JustAnswer : Intent

        /** "That was great" / "that's not what I asked for", right after a result. */
        data class Feedback(val good: Boolean) : Intent

        /** A plain yes or no to the job that is waiting for one. */
        data object Yes : Intent
        data object No : Intent

        /** "Open it", "show me the page": the page the last result points to. */
        data object OpenLink : Intent

        /** "Buy it", "order it for me": the same page, after a yes. */
        data object Buy : Intent

        /** "Next brain", "switch your brain to Groq", "use Claude as your brain". [name] null: the next service that is ready. */
        data class Brain(val name: String?) : Intent

        /** "Next model", "try another model": the next model of the service in use. */
        data object NextModel : Intent

        /** "Which brain are you using?" */
        data object WhichBrain : Intent

        /** Work for the laptop; [task] is cfg's request without the lead-in. [named]: cfg said "the laptop" himself. */
        data class Delegate(val task: String, val named: Boolean = false) : Intent

        /** Everything else: the tools and the model carry on. */
        data object Chat : Intent
    }

    /** Said when a job starts. Short, like a person who has just taken something on. */
    val ACKS = listOf(
        "On it. I'll tell you when it's back.",
        "Checking that now. I'll report back when it's done.",
        "Got it. The laptop's on it, and I'll tell you when it's ready.",
        "Starting that now. You'll hear from me when it's done.",
    )

    /** The same for a job the phone does itself: no laptop has it. */
    val PHONE_ACKS = ACKS.filterNot { it.contains("laptop", ignoreCase = true) } + "Got it. I'm on it, and I'll tell you when it's ready."

    private fun rx(pattern: String) = Regex(pattern, RegexOption.IGNORE_CASE)

    private const val MACHINE = "(?:laptop|computer|pc|desktop|swarm)"

    /** "the laptop", "my laptop", "your computer". Not "a laptop": that is any laptop, as in "get a laptop for my son". */
    private const val THE = "(?:the|my|your)"
    private const val WORK =
        "(?:job|task|research|report|build|work|search|draft|plan|summary|comparison|analysis|code|app|script|write-?up|list|spreadsheet|document|doc)s?"
    private const val THAT = "(?:that|it|this)(?: one)?"

    /** Words in front of a request that say nothing about it. */
    private val LEAD = rx("""^(?:(?:hey|hi|ok(?:ay)?|so|and|also|now|well|um+|uh+|alright|all right|please|geegee|geeg)\b[, ]*)+""")
    private val POLITE = rx("""^(?:(?:can|could|would|will) you (?:please |go ahead and |just )?|i (?:need|want|would like|'d like) you to |go ahead and |go |help me )""")

    private val REDO = listOf(
        rx("""^(?:do|run|try|handle) $THAT (?:on|with) $THE $MACHINE$"""),
        rx("""^(?:have|get|ask|tell|let) $THE $MACHINE(?: to)? (?:do|handle|take|try|run) $THAT$"""),
        rx("""^(?:hand|pass) $THAT (?:off|over)(?: to $THE $MACHINE)?$"""),
        rx("""^send $THAT to $THE $MACHINE$"""),
        rx("""^delegate $THAT$"""),
    )

    private val TO_LAPTOP = rx("""^(?:have|get|ask|tell|let) $THE $MACHINE(?: to)? (.+)$""")
    // Only "the": "the screen flickers on my laptop" talks about a laptop, it is not work for this one.
    private val ON_LAPTOP = rx("""^(.+?),? (?:on|using) the $MACHINE$""")
    private val BACKGROUND_FIRST = rx("""^in the background,? (.+)$""")
    private val BACKGROUND_LAST = rx("""^(.+?),? in the background$""")

    /** Things the laptop app cannot do through a hand-off, whoever they are named for. */
    private val NOT_A_JOB = rx("""^(?:open|launch|start|close|play|pause|resume|stop|turn|switch|mute)\b""")

    private val STATUS = listOf(
        rx("""^what(?:'s| is| are) you working on(?: (?:right )?now)?$"""),
        rx("""^what(?:'s| is) $THE $MACHINE (?:working on|doing|up to)(?: (?:right )?now)?$"""),
        rx("""^(?:any|got any|is there any) (?:updates?|progress)(?: (?:on|about|with) .+)?$"""),
        rx("""^(?:what(?:'s| is) (?:the|your) )?status(?: update| report)?(?: (?:on|of) .+)?$"""),
        rx("""^what(?:'s| is) on your plate$"""),
        rx("""^what(?:'s| is) (?:running|in progress|in the works)$"""),
        rx("""^what (?:jobs|tasks) (?:are|do you have) (?:running|going|open)$"""),
        rx("""^what needs my (?:input|yes|approval|attention)$"""),
    )

    private val STATUS_WITH_WORK = listOf(
        rx("""^(?:is|are) (?:it|that|this|they|the $WORK) (?:done|finished|ready|back)(?: yet)?$"""),
        rx("""^are you (?:done|finished)(?: yet| with (?:it|that|the $WORK))?$"""),
        rx("""^how(?:'s| is) (?:that|the $WORK) (?:going|coming(?: along)?|doing)$"""),
        rx("""^how(?:'s| is) it going with (?:that|it|the $WORK)$"""),
        rx("""^are you (?:still )?working on (?:it|that|anything|something|the $WORK)$"""),
        rx("""^what are you doing(?: (?:right )?now)?$"""),
        rx("""^(?:did|has|have) (?:it|that|you|the $WORK) (?:finish(?:ed)?|come back|get back)(?: yet)?$"""),
        rx("""^check on (?:it|that|the $WORK)$"""),
    )

    private val CANCEL = listOf(
        rx("""^(?:cancel|abort|scrap|drop|kill) (?:$THAT|the $WORK|everything|all(?: of (?:it|them|that))?|them all|all (?:of )?(?:the )?(?:jobs|tasks|work))$"""),
        rx("""^stop working on (?:$THAT|the $WORK|everything|all of (?:it|them))$"""),
        rx("""^never ?mind (?:that|it|the $WORK)$"""),
    )
    private val EVERYTHING = rx("""\b(?:everything|all)\b""")

    private val RESULT = listOf(
        rx("""^what did (?:you|it|$THE $MACHINE) (?:find|find out|come up with|get|say|learn|turn up)$"""),
        rx("""^(?:read|tell|give|show) (?:me )?(?:it|that|the (?:results?|report|answer|rest|whole thing|findings|full (?:version|answer|report)))(?: out)?(?: to me)?$"""),
        rx("""^what(?:'s| is| was) the (?:result|answer|verdict)$"""),
        rx("""^let'?s hear it$"""),
    )

    private val JUST_ANSWER = listOf(
        rx("""^(?:(?:no|nope|nah)[, ]+)?(?:just )?(?:answer|tell me)(?: it| that| me)?(?: yourself| now| here| directly)?$"""),
        rx("""^(?:(?:no|nope|nah)[, ]+)?(?:don'?t|do not) (?:send|hand|give|pass) $THAT (?:to $THE $MACHINE|off|over)$"""),
        rx("""^(?:(?:no|nope|nah)[, ]+)?(?:just )?you (?:do|answer|handle) (?:it|that)$"""),
        rx("""^(?:(?:no|nope|nah)[, ]+)?(?:not|don'?t use) $THE $MACHINE$"""),
    )

    private const val VERY = "(?:really |very |so |pretty |actually )?"
    private val GOOD = listOf(
        rx("""^(?:that(?:'s| was| is)|it(?:'s| was)|this is) $VERY(?:good|great|perfect|awesome|excellent|helpful|useful|amazing|spot on|exactly (?:right|what i (?:wanted|needed|asked for)))$"""),
        rx("""^(?:good|great|nice|awesome) (?:job|work|one)$"""),
        rx("""^(?:well done|thumbs up|nailed it)$"""),
    )
    private val BAD = listOf(
        rx("""^(?:that(?:'s| was| is)|it(?:'s| was)|this is) $VERY(?:wrong|bad|off|useless|terrible|not (?:right|good|helpful|useful|it|what i (?:wanted|needed|meant|asked(?: for)?)))$"""),
        rx("""^(?:thumbs down|bad job|not helpful)$"""),
    )

    /** The model service that does the larger jobs. Always with the word itself, so "switch to Claude" still opens the app. */
    private const val BRAIN = "(?:cloud )?(?:brain|model)"
    private fun next(word: String) = listOf(
        // "go to the next brain": the polite-words pass takes a leading "go" for "go ahead".
        rx("""^(?:(?:use|try|pick|switch to|swap to|change to|move to|to) )?(?:the |a |an |your )?(?:next|another|other|different) (?:cloud )?$word$"""),
        rx("""^(?:swap|switch|change|rotate|cycle)(?: through)? (?:the |your )?(?:cloud )?${word}s?$"""),
    )

    /** A brain is a service; a model is one of that service's models. */
    private val NEXT_BRAIN = next("brain")
    private val NEXT_MODEL = next("model")
    private val USE_BRAIN = listOf(
        rx("""^(?:switch|swap|change|set|move) (?:the |your )?$BRAIN to (.+)$"""),
        rx("""^(?:use|try|pick) (.+?) (?:as|for) (?:the |your )?$BRAIN$"""),
        rx("""^(?:(?:switch|swap|change|move)(?: over)? )?to (?:the |your )?(.+?) $BRAIN$"""),
        rx("""^(?:use|try) (?:the |your )?(.+?) $BRAIN$"""),
    )
    private val WHICH_BRAIN = listOf(
        rx("""^(?:which|what) $BRAIN (?:are you (?:using|on|running(?: on)?)|is (?:on|active|in use)|do you use)(?: (?:right )?now)?$"""),
        rx("""^what(?:'s| is) your $BRAIN(?: (?:right )?now)?$"""),
    )

    private val YES = rx("""^(?:yes|yeah|yep|yup|sure|ok(?:ay)?|go ahead|do it|go for it|approved?|please do|confirm(?:ed)?)(?:[, ]+(?:yes|yeah|please|go ahead|do it|go for it|that'?s fine))*$""")
    private val NO = rx("""^(?:no|nope|nah|don'?t|do not|never ?mind|cancel(?: it| that)?|stop|deny|denied|not now)(?:[, ]+(?:no|don'?t|thanks|thank you|cancel it|never ?mind))*$""")

    /** Requests the phone's own tools take: never a laptop job, whatever verb they start with. */
    private val PHONE_THING = rx(
        """^(?:create|make|write|generate|compose|prepare|set|add|start|send|play|open|call|text|remind)\b(?: (?:me|up))?(?: (?:a|an|the|my|some))?(?: (?:new|quick|short))? """ +
            """(?:note|reminder|alarm|timer|text|message|sms|call|playlist|routine|event|appointment|meeting|shortcut)\b""",
    )

    private val QUESTION_WORDS = setOf(
        "what", "what's", "whats", "who", "who's", "whom", "whose", "when", "where", "where's", "why", "how", "how's", "which",
        "is", "are", "was", "were", "do", "does", "did", "should", "shall", "am", "have", "has", "had", "may", "might", "can", "could", "would", "will",
    )

    /** First words that say nothing about the kind of job, so nothing is learned under them. */
    private val NO_KEY = QUESTION_WORDS + setOf(
        "i", "i'm", "im", "i've", "you", "we", "it", "it's", "that", "that's", "this", "the", "a", "an", "my", "your", "there",
        "yes", "no", "ok", "okay", "so", "well", "and", "but", "or", "if", "to", "in", "on", "for", "with", "not", "just",
        "let", "lets", "tell", "give", "show", "say", "thanks", "thank",
    )

    private const val SURE_VERBS =
        "research|look into|dig into|investigate|find out (?:everything|all|more|what you can) about|put together|draft|write up|refactor|debug|" +
            "compile|analy[sz]e|compare|summari[sz]e|plan(?: out)?|design|outline|work on|start (?:working )?on|figure out|come up with|" +
            "brainstorm|build|code(?: up)?|program|develop"
    private val SURE = rx("""^(?:$SURE_VERBS)\b""")

    private const val DELIVERABLE =
        "report|essay|plan|proposal|outline|summary|document|doc|spreadsheet|sheet|table|presentation|deck|slides|script|program|app|" +
            "website|site|web ?page|tool|function|class|comparison|analysis|guide|tutorial|article|post|blog|story|speech|resume|" +
            "cover letter|business plan|budget|schedule|itinerary|study guide|cheat sheet|readme|spec|strategy|roadmap|checklist|" +
            "breakdown|overview|write-?up|list of|game|bot|api|database|landing page|pitch|letter|poem|song|lyrics"
    private val MAKE = rx(
        """^(?:create|make|write|generate|compose|prepare|produce|give me|get me)\b(?: (?:me|us|up))?(?: (?:a|an|the|some|my|our))? (?:[\w'-]+ ){0,3}?(?:$DELIVERABLE)\b""",
    )

    private const val IT = "(?:it|that|this|that one|this one|one|the (?:link|page|site|website|listing|product|store|phone|one)|that (?:link|page|site|website|listing|one))"
    private val OPEN_LINK = listOf(
        rx("""^(?:open|show|show me|pull up|bring up|go to|take me to|load|launch)(?: up)? $IT(?: up)?(?: for me)?$"""),
        rx("""^(?:pull|bring|open) (?:it|that) up(?: for me)?$"""),
        rx("""^(?:show me|take me there|let me see(?: it)?|let'?s see(?: it)?)$"""),
        // "go to that link": the polite-words pass takes a leading "go" for "go ahead".
        rx("""^(?:go )?to $IT(?: for me)?$"""),
    )
    private val BUY = listOf(
        rx("""^(?:buy|order|purchase|get) $IT(?: for me| now| then)*$"""),
        rx("""^add $IT to (?:my |the )?(?:cart|basket)$"""),
    )

    private const val QUALITY = "(?:best|top|cheapest|cheap|fastest|good|great|right|decent|affordable|budget|reliable|well[- ]reviewed|under \\$?\\d+)"
    private val FIND = rx("""^(?:find|get|pick|choose)(?: me| us)? .*\b$QUALITY\b""")
    private val LOOK_FOR = rx("""^(?:look for|search for|shop for|hunt for|track down|recommend|suggest)\b""")
    private val BEST_QUESTION = rx("""^(?:what(?:'s| is| are)|which(?: is| are)?|who(?:'s| is)?) (?:the )?(?:best|top|cheapest|fastest|newest|latest|most \w+)\b""")
    private const val FIND_WORDS = 4

    /** "Find me the best …", "look for …", and "what's the best … right now": work for the web, not the model's memory. */
    private fun asksToFind(request: String): Boolean = when {
        words(request) < FIND_WORDS -> false
        FIND.containsMatchIn(request) || LOOK_FOR.containsMatchIn(request) -> true
        BEST_QUESTION.containsMatchIn(request) -> app.geeg.assist.SearchGate.decide(request).decision == app.geeg.assist.SearchGate.Decision.WEB
        else -> false
    }

    /** [said] without surrounding space, quotes and closing punctuation. */
    private fun normalize(said: String): String = said.trim().trim('"', '\'', '“', '”').trim().trimEnd('.', '!', '?', '…', ',', ' ')

    /** [text] without the words in front that say nothing about the request. */
    private fun bare(text: String): String {
        var t = text.replace(LEAD, "")
        t = t.replace(POLITE, "")
        return t.replace(LEAD, "").trim()
    }

    private fun words(text: String): Int = text.split(Regex("\\s+")).count { it.isNotBlank() }

    private fun List<Regex>.match(text: String) = any { it.containsMatchIn(text) }

    /**
     * What [said] asks of the conductor. [learned] is what cfg taught about a kind of request (see
     * [DelegationMemory]): true = laptop, false = answer here, null = no preference.
     */
    fun intent(said: String, scene: Scene = Scene(), learned: (String) -> Boolean? = { null }): Intent {
        val text = normalize(said)
        if (text.isEmpty()) return Intent.Chat
        val request = bare(text)
        if (request.isEmpty()) return Intent.Chat

        // A yes or no only counts as the whole answer; anything longer is talk.
        if (scene.waiting || scene.buying) {
            if (YES.matches(text)) return Intent.Yes
            if (NO.matches(text)) return Intent.No
        }
        if (WHICH_BRAIN.match(request)) return Intent.WhichBrain
        if (NEXT_BRAIN.match(request)) return Intent.Brain(null)
        if (NEXT_MODEL.match(request)) return Intent.NextModel
        USE_BRAIN.firstNotNullOfOrNull { it.find(request)?.groupValues?.get(1)?.trim() }?.takeIf { it.isNotEmpty() }?.let { return Intent.Brain(it) }
        if (REDO.match(request)) return Intent.Redo
        named(request)?.let { task ->
            return if (words(task) >= 2 && !NOT_A_JOB.containsMatchIn(task)) Intent.Delegate(task, named = true) else Intent.Chat
        }
        if (STATUS.match(request)) return Intent.Status
        if ((scene.open || scene.recent) && STATUS_WITH_WORK.match(request)) return Intent.Status
        if (scene.open && CANCEL.match(request)) return Intent.Cancel(all = EVERYTHING.containsMatchIn(request))
        if ((scene.open || scene.recent) && RESULT.match(request)) return Intent.Result
        if (scene.justStarted && JUST_ANSWER.match(text)) return Intent.JustAnswer
        if (scene.justTold) {
            if (GOOD.match(request)) return Intent.Feedback(good = true)
            if (BAD.match(request)) return Intent.Feedback(good = false)
        }
        if (scene.link) {
            if (BUY.match(request)) return Intent.Buy
            if (OPEN_LINK.match(request)) return Intent.OpenLink
        }

        if (PHONE_THING.containsMatchIn(request)) return Intent.Chat
        // With a worker on the phone, finding and shopping are jobs, and so is a question only today's web can answer.
        if (scene.worker && asksToFind(request)) return if (learned(request) == false) Intent.Chat else Intent.Delegate(request)
        val first = request.substringBefore(' ').lowercase()
        if (first in QUESTION_WORDS) return Intent.Chat
        if (words(request) < 3) return Intent.Chat
        val taught = learned(request)
        if (SURE.containsMatchIn(request) || MAKE.containsMatchIn(request)) {
            return if (taught == false) Intent.Chat else Intent.Delegate(request)
        }
        return if (taught == true) Intent.Delegate(request) else Intent.Chat
    }

    /** The job in a request that names the laptop for it ("have the laptop …", "… on the laptop"), or null. */
    private fun named(request: String): String? {
        for (pattern in listOf(TO_LAPTOP, BACKGROUND_FIRST, ON_LAPTOP, BACKGROUND_LAST)) {
            val task = pattern.find(request)?.groupValues?.get(1)?.trim()?.trim(',', ':')?.trim()
            if (task.isNullOrEmpty()) continue
            // "is anything running on the laptop" asks about the laptop; only "ask the laptop …" hands a question over.
            val asksAbout = pattern !== TO_LAPTOP && pattern !== BACKGROUND_FIRST && task.substringBefore(' ').lowercase() in QUESTION_WORDS
            if (!asksAbout) return task
        }
        return null
    }

    /** The word a learned preference is filed under: the first word of the request, when it names the job. */
    fun key(request: String): String? {
        val first = bare(normalize(request)).substringBefore(' ').lowercase().trim(',', ':', ';')
        return first.takeIf { it.length >= 3 && it.all { c -> c.isLetter() || c == '-' } && it !in NO_KEY }
    }

    private const val TITLE_CHARS = 48

    /** On screen a job's name has two lines to itself; said aloud it stays short. */
    const val SHOWN_TITLE_CHARS = 90

    /** A job's name: cfg's own words, capitalised and cut at a word after [max] characters. */
    fun title(task: String, max: Int = TITLE_CHARS): String {
        val clean = task.trim().replace(Regex("\\s+"), " ").trimEnd('.', '!', '?')
        val short = if (clean.length <= max) clean else clean.take(max).substringBeforeLast(' ').trimEnd(',', ';', ':') + "…"
        return short.replaceFirstChar { it.uppercase() }
    }

    /** A job named inside a sentence: its title without the capital. */
    private fun phrase(job: DotJob): String = phrase(job.task)

    fun phrase(task: String): String = title(task).let { t ->
        if (t.length > 1 && t[1].isUpperCase() || t.startsWith("I ")) t else t.replaceFirstChar { it.lowercase() }
    }

    private fun listed(names: List<String>): String = when (names.size) {
        0 -> ""
        1 -> names[0]
        else -> names.dropLast(1).joinToString(", ") + " and " + names.last()
    }

    private fun ago(millis: Long): String {
        val minutes = millis / 60_000
        return when {
            minutes < 1 -> "just now"
            minutes < 60 -> "$minutes minute${if (minutes == 1L) "" else "s"} ago"
            minutes < 48 * 60 -> (minutes / 60).let { "$it hour${if (it == 1L) "" else "s"} ago" }
            else -> "${minutes / (24 * 60)} days ago"
        }
    }

    /** "What are you working on?": what is running, what waits for a yes, and what came back unheard. */
    fun status(jobs: List<DotJob>, now: Long): String {
        val working = jobs.filter { it.state == DotJob.State.WORKING }
        val waiting = jobs.filter { it.state == DotJob.State.WAITING_FOR_YES }
        val back = jobs.filter { it.state == DotJob.State.DONE && !it.told }
        val failed = jobs.filter { it.state == DotJob.State.FAILED && !it.told }
        val parts = ArrayList<String>()
        when (working.size) {
            0 -> Unit
            1 -> {
                val job = working[0]
                val where = job.progress.takeIf { it.isNotBlank() && !it.equals(job.laptopState, ignoreCase = true) && it.any(Char::isDigit) }
                parts += "I'm working on one thing: ${phrase(job)}, started ${ago(now - job.startedAt)}." + (where?.let { " So far: ${it.trim().trimEnd('.')}." } ?: "")
            }
            else -> parts += "I'm working on ${working.size} things: ${listed(working.map(::phrase))}."
        }
        when (waiting.size) {
            0 -> Unit
            1 -> parts += "One is waiting for your yes: ${phrase(waiting[0])}."
            else -> parts += "${waiting.size} are waiting for your yes: ${listed(waiting.map(::phrase))}."
        }
        when (back.size) {
            0 -> Unit
            1 -> parts += "One is done and you haven't heard it: ${phrase(back[0])}."
            else -> parts += "${back.size} are done and you haven't heard them: ${listed(back.map(::phrase))}."
        }
        when (failed.size) {
            0 -> Unit
            1 -> parts += "One didn't work: ${phrase(failed[0])}."
            else -> parts += "${failed.size} didn't work: ${listed(failed.map(::phrase))}."
        }
        return neat(if (parts.isEmpty()) "Nothing's running right now." else parts.joinToString(" "))
    }

    /** A job's name that was cut short ends in "…": the sentence's own full stop after it is one mark too many. */
    internal fun neat(sentence: String): String = sentence.replace("….", "…")

    /** Up to this much of a result is said whole. */
    private const val SAY_WHOLE_CHARS = 300
    private const val SAY_FIRST_CHARS = 280
    private const val SAY_MORE_CHARS = 1_400

    /** How a job that ended is said: short, the result first, the rest left on screen. */
    fun done(job: DotJob): String = neat(ended(job))

    private fun ended(job: DotJob): String = when (job.state) {
        DotJob.State.DONE -> {
            val head = "Done: ${phrase(job)}."
            val all = speakable(withoutHeading(job.text.orEmpty()))
            val short = job.spoken?.let(::speakable).orEmpty()
            when {
                // The worker's own short version, when it gave one.
                short.isNotEmpty() -> "$head $short" + if (all.length > short.length) " The rest is on screen." else ""
                all.isEmpty() -> "$head It came back empty."
                all.length <= SAY_WHOLE_CHARS -> "$head $all"
                else -> "$head ${firstSentences(all, SAY_FIRST_CHARS)} The rest is on screen."
            }
        }
        DotJob.State.FAILED ->
            "That didn't work: ${phrase(job)}." + (
                job.error?.trim()?.trimEnd('.')?.takeIf { it.isNotEmpty() }
                    ?.let { if (job.onPhone) " ${it.replaceFirstChar(Char::uppercase)}." else " The laptop said: $it." } ?: ""
                )
        DotJob.State.CANCELLED -> "I dropped ${phrase(job)}."
        DotJob.State.WORKING -> "It's not back yet: ${phrase(job)}."
        DotJob.State.WAITING_FOR_YES -> "It's waiting for your yes: ${phrase(job)}."
    }

    /** More of a result cfg has already heard the start of. */
    fun more(job: DotJob): String {
        val all = speakable(withoutHeading(job.text.orEmpty()))
        return when {
            all.isEmpty() -> done(job)
            all.length <= SAY_MORE_CHARS -> all
            else -> firstSentences(all, SAY_MORE_CHARS) + " That's the main part; the whole thing is on screen."
        }
    }

    /** A result often opens with its own title line; said aloud it only repeats the job's name. */
    private fun withoutHeading(text: String): String {
        val lines = text.trim().lines()
        return if (lines.size > 1 && lines[0].trimStart().startsWith("#")) lines.drop(1).joinToString("\n") else text
    }

    private val SENTENCE_END = Regex("""(?<=[.!?])\s+""")

    /** Whole sentences from the start of [text], up to about [max] characters; always at least one. */
    private fun firstSentences(text: String, max: Int): String {
        val out = StringBuilder()
        for (sentence in text.split(SENTENCE_END)) {
            if (out.isNotEmpty() && out.length + 1 + sentence.length > max) break
            if (out.isNotEmpty()) out.append(' ')
            out.append(sentence)
            if (out.length >= max) break
        }
        if (out.length <= max + 40) return out.toString()
        return out.take(max).toString().substringBeforeLast(' ').trimEnd(',', ';', ':') + "…"
    }

    private val FENCE = Regex("""```.*?(```|$)""", RegexOption.DOT_MATCHES_ALL)
    private val LINK = Regex("""\[([^\]]+)]\([^)]*\)""")
    private val URL = Regex("""https?://\S+""")
    private val LINE_MARK = Regex("""^\s*(?:#{1,6}\s+|[-*+•]\s+|\d{1,2}[.)]\s+|>\s+)+""")
    private val TABLE_RULE = Regex("""^\s*\|?[\s:|-]+\|?\s*$""")
    private val EMPHASIS = Regex("""(\*\*|__|\*|_|`|~~)""")

    /** [text] as it can be read out: no headings, list marks, emphasis, code or links. */
    fun speakable(text: String): String {
        val lines = text.replace(FENCE, " ").lines()
            .filterNot { it.contains('|') && TABLE_RULE.matches(it) }
            .map { line ->
                line.replace(LINE_MARK, "")
                    .replace(LINK, "$1")
                    .replace(URL, "")
                    .replace(EMPHASIS, "")
                    .replace('|', ',')
                    .replace(Regex("\\s+"), " ")
                    .trim()
                    .trim(',')
                    .trim()
            }
            .filter { it.isNotEmpty() }
            .map { if (it.last() in ".!?:;,") it else "$it." }
        return lines.joinToString(" ").replace(Regex("\\s+"), " ").replace(" .", ".").trim()
    }
}
