package app.geeg.agent

import app.geeg.tools.WebSearch
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** The web, as a larger job needs it. */
interface Web {
    suspend fun search(query: String, limit: Int = 5): List<WebSearch.Hit>

    /** The readable text of a page, at most [maxChars] of it; null when it could not be read. */
    suspend fun read(url: String, maxChars: Int): String?
}

/**
 * What a job came back with: [text] is the whole write-up with its sources, [spoken] the two or
 * three sentences said aloud, [link] the one page to open (to see the pick, or to buy it).
 */
data class Report(val text: String, val spoken: String, val link: String?, val model: String, /** The service that model answered through. */ val service: String = "")

/**
 * Does a larger job the way a careful person would: works out what to look for, searches, reads
 * the pages, and writes an answer that gives its reasons and names its sources. What cfg has saved
 * about the thing ("my phone swarm") goes to the writer, so the answer fits what he has; nothing
 * personal does. A coding job skips the web and goes to the coding model.
 *
 * Every step that needs thinking asks [brain]; without an answer from it there is no report (null)
 * and the caller lets the phone's own model answer as before.
 */
class Researcher(
    private val brain: Brain,
    private val web: Web,
    /** What Geegee's memory holds about the task, as lines. */
    private val recall: suspend (String) -> List<String> = { emptyList() },
    private val private: Private = Private(),
) {
    private data class Source(val title: String, val url: String, val text: String)

    suspend fun run(task: String, progress: (String) -> Unit): Report? {
        // cfg is "the user" to a model outside: his own name for himself stays here too.
        // Memory hands over its nearest lines, near or not: only one that shares a telling word with the task goes along.
        val notes = runCatching { recall(task) }.getOrDefault(emptyList())
            .filter { it.isNotBlank() && !private.personal(it) && bearsOn(it, task) }.take(MAX_NOTES).map(::withoutCfg)
        if (CODE_TASK.containsMatchIn(task)) {
            progress("Writing the code")
            return write(Purpose.CODE, CODER, task, notes, emptyList(), emptyList(), searched = false)
        }
        progress("Working out what to look for")
        val queries = plan(task, notes)
        progress("Searching the web")
        val hits = queries.flatMap { q -> runCatching { web.search(q, PER_QUERY) }.getOrDefault(emptyList()) }
        val pages = pick(hits)
        val sources = if (pages.isEmpty()) emptyList() else {
            progress("Reading ${pages.size} page${if (pages.size == 1) "" else "s"}")
            coroutineScope {
                pages.map { hit ->
                    async {
                        val text = runCatching { web.read(hit.url, PAGE_CHARS) }.getOrNull()?.trim().orEmpty()
                        // A page that cannot be read still has what the search said about it.
                        Source(hit.title, hit.url, if (text.length >= MIN_PAGE_CHARS) text else hit.snippet)
                    }
                }.awaitAll().filter { it.text.isNotBlank() }
            }
        }
        progress("Writing it up")
        return write(Purpose.REASON, WRITER, task, notes, sources, hits.map { it.url }, searched = queries.isNotEmpty())
    }

    /** Up to three searches from the brain; its own words as the one search when that fails. */
    private suspend fun plan(task: String, notes: List<String>): List<String> {
        val ask = "Task: ${withoutCfg(task)}" + notesBlock(notes) +
            "\n\nGive up to three web search queries that would find what is needed to do this task well. " +
            "Reply with JSON only: {\"queries\": [\"...\"]}. An empty list if no search is needed."
        val reply = brain.ask(Purpose.QUICK, listOf(BrainMessage("system", PLANNER), BrainMessage("user", ask)), maxTokens = 600) as? BrainReply.Text
        return reply?.let { queriesIn(it.text) } ?: listOf(asQuery(task))
    }

    private suspend fun write(
        purpose: Purpose, system: String, task: String, notes: List<String>, sources: List<Source>, found: List<String>, searched: Boolean,
    ): Report? {
        val body = buildString {
            append("Task: ").append(withoutCfg(task))
            append(notesBlock(notes))
            if (searched && sources.isEmpty()) {
                append("\n\nNo sources could be found. Say that you could not check this on the web, then answer from what you know.")
            }
        }
        // What was read on the web goes as its own message, marked as public text: a page's phone number is not cfg's.
        val pages = if (sources.isEmpty()) null else BrainMessage(
            "user",
            "Sources:" + sources.mapIndexed { i, s -> "\n\n[${i + 1}] ${s.title} — ${s.url}\n${s.text}" }.joinToString(""),
            fromWeb = true,
        )
        // Room for a model that thinks before it writes: with 2,400 a write-up came back cut off in the middle of a sentence (N30, Dec 18).
        val reply = brain.ask(purpose, listOfNotNull(BrainMessage("system", system), BrainMessage("user", body), pages), maxTokens = WRITE_TOKENS) as? BrainReply.Text
            ?: return null
        return report(reply, sources, found)
    }

    private fun report(reply: BrainReply.Text, sources: List<Source>, found: List<String>): Report {
        val lines = reply.text.trim().lines()
        val spokenLine = lines.firstOrNull { it.trim().startsWith("SPOKEN:", ignoreCase = true) }
        val linkLine = lines.lastOrNull { it.trim().startsWith("LINK:", ignoreCase = true) }
        val body = lines.filter { it !== spokenLine && it !== linkLine }.joinToString("\n").trim()
        val spoken = spokenLine?.substringAfter(':')?.trim()?.takeIf { it.isNotEmpty() } ?: firstSentences(body)
        // Only a page that was really found: a made-up address opens nothing.
        val known = (found + sources.map { it.url }).toSet()
        val link = linkLine?.substringAfter(':')?.trim()?.trim('<', '>', '.', ' ')
            ?.takeIf { it in known || sources.any { s -> it.startsWith("http") && s.text.contains(it) } }
        val listed = if (sources.isEmpty()) "" else "\n\nSources:\n" + sources.mapIndexed { i, s -> "[${i + 1}] ${s.title} — ${s.url}" }.joinToString("\n")
        return Report(body + listed, spoken, link, reply.model, reply.provider)
    }

    /** The pages worth reading: no videos or social feeds, not the same page twice, at most two from one site. */
    private fun pick(hits: List<WebSearch.Hit>): List<WebSearch.Hit> {
        val perHost = HashMap<String, Int>()
        return hits.distinctBy { it.url }.filter { hit ->
            val host = host(hit.url)
            if (host.isEmpty() || SKIP_HOSTS.any { host == it || host.endsWith(".$it") } || hit.url.substringBefore('?').endsWith(".pdf", ignoreCase = true)) return@filter false
            (perHost.merge(host, 1, Int::plus) ?: 1) <= PER_HOST
        }.take(MAX_PAGES)
    }

    private fun notesBlock(notes: List<String>) =
        if (notes.isEmpty()) "" else "\n\nWhat the user has saved that may matter:\n" + notes.joinToString("\n") { "- $it" }

    companion object {
        private const val MAX_NOTES = 5
        private const val PER_QUERY = 5
        private const val MAX_PAGES = 5
        private const val PER_HOST = 2
        private const val PAGE_CHARS = 6_000
        private const val MIN_PAGE_CHARS = 200

        /** The most a write-up may take, the model's own thinking included. How long the answer is, the prompt says. */
        private const val WRITE_TOKENS = 6_000

        private val SKIP_HOSTS = setOf("youtube.com", "youtu.be", "facebook.com", "instagram.com", "tiktok.com", "pinterest.com", "x.com", "twitter.com")

        /** Asking for something to be written in code, not asking about code. */
        private val CODE_TASK = Regex(
            """^(?:please |can you |could you )?(?:write|code|build|create|make|generate|implement|fix|debug|refactor|program|develop)\b.*""" +
                """\b(?:code|script|function|program|regex|query|class|app|bot|api|unit tests?|algorithm|bug|stack ?trace|python|kotlin|java|javascript|typescript|bash|powershell|sql|html|css)\b""",
            RegexOption.IGNORE_CASE,
        )

        private const val PLANNER = "You plan web research. You reply with JSON only."

        private const val FORMAT =
            "Write for the user, who hears a short summary and reads the rest on a phone.\n" +
                "First line: SPOKEN: then two or three plain spoken sentences with the answer itself.\n" +
                "Last line: LINK: then the one web address from the sources that the user should open (the page of the thing you picked, where it can be seen or bought), or LINK: none.\n" +
                "Plain text only: no markdown tables, no headings with #."

        // The notes come last and with an "if": told to say "how it fits what the user already has", a strong model wrote
        // a paragraph about notes that had nothing to do with the task (N30, Dec 18, Sonnet: "your saved notes only show
        // failed attempts to open apps and search"). With this wording it left them out, twice out of twice.
        private const val WRITER =
            "You are a careful researcher writing up an answer.\n" + FORMAT + "\n" +
                "Between those two lines write the full answer: what you recommend and why, with the numbers from the sources; " +
                "two other options and when each would be the better pick; and what you could not confirm. " +
                "If a saved note bears on the choice, also say how the pick fits what the user already has; if none does, write nothing about the notes, " +
                "not even that they did not matter. " +
                "Cite the sources as [1], [2]. Use only what the sources and notes say for facts and prices; " +
                "if they do not settle something, say so instead of guessing."

        private const val CODER =
            "You are an expert programmer.\n" + FORMAT + "\n" +
                "Between those two lines give the complete, working code and a short note on how to run it. Say plainly what you could not test."

        /** Words that ask or weigh but say nothing about what the task is about. */
        private val SAYS_LITTLE = setOf(
            "find", "best", "good", "great", "better", "look", "search", "research", "recommend", "suggest", "pick", "choose", "what", "which", "where",
            "with", "that", "this", "from", "have", "under", "over", "about", "some", "your", "mine", "please", "could", "would", "should", "right",
            "cheap", "cheapest", "budget", "dollar", "price", "want", "need", "like", "them", "they", "then", "than", "into", "open", "show", "tell",
            "give", "make", "does", "most", "more", "less", "very", "just", "also", "when", "will", "were", "been", "came", "back", "work", "worked",
        )

        private fun telling(text: String): Set<String> =
            Said.norm(text).split(' ').map { it.removeSuffix("s") }.filter { it.length >= 4 && it !in SAYS_LITTLE }.toSet()

        /** True when [note] shares a word that says something with [task] ("phone swarm" with "my phone swarm"). */
        internal fun bearsOn(note: String, task: String): Boolean = telling(task).let { wanted -> telling(note).any { it in wanted } }

        private val CFG = Regex("""\bcfg\b""", RegexOption.IGNORE_CASE)

        /** [text] with cfg's own name for himself turned into "the user". */
        internal fun withoutCfg(text: String): String = CFG.replace(text) { if (it.range.first == 0) "The user" else "the user" }

        private val LEAD_IN = Regex(
            """^(?:please |can you |could you )?(?:find|get|look up|look for|search for|research|recommend|suggest|pick|choose)(?: me| us)?(?: the| a| an| some)? """,
            RegexOption.IGNORE_CASE,
        )

        /** [task] as a search: without the words that only ask. */
        internal fun asQuery(task: String): String = task.trim().trimEnd('.', '?', '!').replace(LEAD_IN, "").trim()

        /** The queries in a planner's reply; null when it is not the list that was asked for. */
        internal fun queriesIn(reply: String): List<String>? {
            val start = reply.indexOf('{')
            val end = reply.lastIndexOf('}')
            if (start < 0 || end <= start) return null
            val list = runCatching { (Json.parseToJsonElement(reply.substring(start, end + 1)) as? JsonObject)?.get("queries") as? JsonArray }.getOrNull() ?: return null
            return list.mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content?.trim() }.filter { it.length in 2..160 }.distinct().take(3)
        }

        private fun host(url: String): String = runCatching { java.net.URI(url).host.orEmpty().removePrefix("www.").lowercase() }.getOrDefault("")

        private fun firstSentences(text: String): String =
            Regex("""(?<=[.!?])\s+""").split(text.replace('\n', ' ').trim()).take(2).joinToString(" ").take(280)
    }
}

/**
 * The conductor's worker for jobs done on the phone ([app.geeg.dot.PhoneWork]): a task inside an
 * app goes to the [ScreenAgent], everything else to the [Researcher].
 */
class AgentWork(
    private val brain: Brain,
    private val researcher: Researcher,
    private val view: ScreenView,
    private val sight: () -> ScreenSight,
    /** The apps on the phone, and the phone's app for a kind of thing. */
    private val apps: () -> List<app.geeg.tools.InstalledApp>,
    private val appFor: (AppKind) -> app.geeg.tools.InstalledApp? = { null },
    /** This app's own package: its screen is in front only while another app is still coming up. */
    private val own: Set<String> = emptySet(),
) : app.geeg.dot.PhoneWork {
    override suspend fun ready(): Boolean = brain.ready()

    override suspend fun takes(said: String): Boolean = screenTask(said) != null

    override suspend fun run(task: String, progress: (String) -> Unit, ask: suspend (String) -> Boolean): app.geeg.dot.PhoneWork.Result? {
        val inApp = screenTask(task)
            ?: return researcher.run(task, progress)?.let { report ->
                // "Written by kimi-k3.1-pro at NVIDIA": cfg swaps between services, so the card says which one it was.
                val by = report.service.substringBefore(',').takeIf { it.isNotBlank() }?.let { "${report.model} at $it" } ?: report.model
                app.geeg.dot.PhoneWork.Result(report.text, report.spoken, report.link, by)
            }
        val kinds = AppKind.entries.mapNotNull { kind -> appFor(kind)?.packageName?.let { it to kind.name } }.toMap()
        val outcome = ScreenAgent(brain, view, sight, confirm = ask, kindOf = { kinds[it] }, own = own).run(inApp, progress)
        val (said, steps) = when (outcome) {
            is ScreenAgent.Outcome.Done -> outcome.said to outcome.steps
            is ScreenAgent.Outcome.Stopped -> outcome.why to outcome.steps
        }
        val log = if (steps.isEmpty()) "" else "\n\nWhat I did in ${inApp.app.label}:\n" + steps.mapIndexed { i, s -> "${i + 1}. $s" }.joinToString("\n")
        return app.geeg.dot.PhoneWork.Result(text = said + log, spoken = said)
    }

    private fun screenTask(said: String): ScreenTask? = runCatching { ScreenTask.parse(said, apps(), appFor) }.getOrNull()
}
