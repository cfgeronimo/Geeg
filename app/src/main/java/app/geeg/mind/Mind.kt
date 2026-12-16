package app.geeg.mind

import app.geeg.providers.ChatMessage
import app.geeg.tools.NotesStore

/**
 * Projects and conversational memory (cfg's spec, Dec 15, sections 3–4), all on the phone.
 * [handle] answers project requests from code, instantly and exactly; [context] gives the model a
 * few lines of what it should keep in mind. Both are used only while their Settings switches are on.
 * Remove: switch off, delete `app.geeg.mind` and its lines in AppContainer.
 */
class Mind(
    private val projects: ProjectStore,
    private val notes: NotesStore?,
    private val now: () -> Long = System::currentTimeMillis,
    /** Sorted memory (MIND_SPEC M3); when set, it is searched instead of the plain notes. */
    private val memory: MemoryStore? = null,
    /** The names of a project's files (files/projects/<id>/). */
    private val files: (Long) -> List<String> = { emptyList() },
) {
    /** The project being talked about: set by name, else the most recently touched one. */
    private var currentId: Long? = null

    private fun current(): Project? =
        projects.projects().let { all -> all.firstOrNull { it.id == currentId } ?: all.maxByOrNull { it.updatedAt } }

    private fun find(name: String): Project? {
        val n = norm(name).removeSuffix(" project")
        if (n in setOf("it", "this", "that", "this one", "that one", "the project")) return current()
        return projects.projects().firstOrNull { norm(it.name) == n }
            ?: projects.projects().firstOrNull { norm(it.name).contains(n) || n.contains(norm(it.name)) }
    }

    /** A reply when [text] is a project request, else null (the model or tools take it). */
    fun handle(text: String, lastAnswer: String? = null): String? {
        val t = text.trim().trimEnd('.', '!', '?').replace(Regex("\\s+"), " ")
        memoryRequest(t, lastAnswer)?.let { return it }
        filesRequest(t)?.let { return it }
        Regex("^(start|create|make|new|open)( a)?( new)? project( called| named)? (.+)$", RegexOption.IGNORE_CASE).find(t)?.let {
            val name = it.groupValues[5].trim()
            find(name)?.takeIf { p -> norm(p.name) == norm(name) }?.let { p -> return "You already have ${p.name}. I'll keep working in it." .also { currentId = p.id } }
            val p = projects.addProject(name.replaceFirstChar(Char::uppercase), now())
            currentId = p.id
            return "Started the project ${p.name}. Tell me the first task whenever you're ready."
        }
        Regex("^(?:let'?s )?(?:work on|switch to|go back to|back to) (?:the )?(.+?)(?: project)?$", RegexOption.IGNORE_CASE).find(t)?.let {
            val p = find(it.groupValues[1]) ?: return null
            currentId = p.id
            return status(p, lead = "Back on ${p.name}.")
        }
        Regex("^(?:add|put)(?: a)?(?: task)? (.+?) (?:to|on|under) (?:the |my )?(.+?)(?: project)?(?: list)?$", RegexOption.IGNORE_CASE).find(t)?.let {
            val p = find(it.groupValues[2]) ?: return null
            return addTask(p, it.groupValues[1])
        }
        Regex("^(?:add|new) (?:a )?task:? (.+)$", RegexOption.IGNORE_CASE).find(t)?.let {
            val p = current() ?: return "Which project is that for? Say \"start a project called …\" first."
            return addTask(p, it.groupValues[1])
        }
        Regex("^(?:i(?:'ve| have)? )?(?:finished|done with|completed?|mark(?:ed)?) (?:the )?(.+?)(?: (?:as )?done)?$", RegexOption.IGNORE_CASE).find(t)?.let {
            return finish(it.groupValues[1])
        }
        Regex("^(?:we|i) decided (?:that |to )?(.+)$", RegexOption.IGNORE_CASE).find(t)?.let {
            val p = current() ?: return null
            projects.addDecision(p.id, it.groupValues[1], now())
            return "Noted for ${p.name}: ${it.groupValues[1]}."
        }
        if (Regex("^(?:what are |list |show )?(?:my |all )?(?:the )?projects$", RegexOption.IGNORE_CASE).matches(t)) {
            val all = projects.projects().sortedByDescending { it.updatedAt }
            if (all.isEmpty()) return "No projects yet. Say \"start a project called …\" to make one."
            return "Your projects: " + all.joinToString("; ") { p ->
                val open = projects.tasks(p.id).count { !it.done }
                "${p.name} ($open open)"
            } + "."
        }
        Regex("^(?:what'?s|what is|what are) (?:left|open|next|remaining|the status|the next step)s?(?: (?:on|for|in|with) (?:the )?(.+?))?(?: project)?$", RegexOption.IGNORE_CASE).find(t)?.let {
            val p = it.groupValues[1].takeIf(String::isNotBlank)?.let(::find) ?: current() ?: return null
            return status(p)
        }
        Regex("^(?:where (?:were|was) (?:we|i)|where did (?:we|i) leave off|continue where (?:we|i) left off|pick up where (?:we|i) left off|what was i (?:doing|working on))(?: (?:on|with) (?:the )?(.+?))?(?: project)?$", RegexOption.IGNORE_CASE).find(t)?.let {
            val p = it.groupValues[1].takeIf(String::isNotBlank)?.let(::find) ?: current() ?: return null
            currentId = p.id
            return status(p, lead = "We were working on ${p.name}.")
        }
        return null
    }

    /** "show the files for garage shelves" / "open garage shelves files": names with links to open them. */
    private fun filesRequest(t: String): String? {
        val name = FILES_FOR.find(t)?.groupValues?.get(1) ?: FILES_OF.find(t)?.groupValues?.get(1) ?: return null
        val p = find(name) ?: return null
        currentId = p.id
        val list = files(p.id)
        if (list.isEmpty()) return "${p.name} has no files yet. Add them on its project page."
        return "${p.name} has ${list.size} file${if (list.size == 1) "" else "s"}: " +
            list.take(5).joinToString(", ") { "[$it](geeg://file/${p.id}/${java.net.URLEncoder.encode(it, "UTF-8").replace("+", "%20")})" } + "."
    }

    /** A link to the project a reply is about, for the chat to show as a button; null if none. */
    fun linkFor(reply: String): String? {
        if (reply.contains("geeg://")) return null
        val p = current() ?: return null
        return if (reply.contains(p.name)) "[Open ${p.name}](geeg://project/${p.id})" else null
    }

    /** "what do you know about me", "show my scripts", "save that as a doc". */
    private fun memoryRequest(t: String, lastAnswer: String?): String? {
        val m = memory ?: return null
        if (Regex("^(?:who are you|what can you do|what are you|tell me about yourself)$", RegexOption.IGNORE_CASE).matches(t)) {
            val self = m.list(MemoryCategory.SELF, 3).sortedBy { it.id }
            if (self.isNotEmpty()) return self.joinToString(" ") { it.text }
        }
        if (Regex("^what (?:do you|else do you) know about me$", RegexOption.IGNORE_CASE).matches(t)) {
            val about = listOf(MemoryCategory.FACT, MemoryCategory.PREFERENCE, MemoryCategory.PERSON, MemoryCategory.EVENT)
                .flatMap { m.list(it, 3) }.take(8)
            if (about.isEmpty()) return "Nothing yet. Tell me \"remember that …\" and I'll keep it, sorted."
            return "Here's what I know: " + about.joinToString("; ") { it.text } + "."
        }
        Regex("^(?:show|list|read)(?: me)? (?:my|all|the)? ?(facts|preferences|people|persons|scripts|docs|events|notes|plans|lessons)$", RegexOption.IGNORE_CASE).find(t)?.let {
            val category = MemoryCategory.named(it.groupValues[1]) ?: return null
            if (category == MemoryCategory.NOTE) return null // the notes tool lists notes
            val items = m.list(category, 5)
            if (items.isEmpty()) return "No ${it.groupValues[1].lowercase()} saved yet."
            return items.joinToString("; ", prefix = "Your ${it.groupValues[1].lowercase()}: ", postfix = ".") { i -> i.text.take(100) }
        }
        Regex("^save (?:that|this|it)(?: as an?)? (doc|script|note|fact)$", RegexOption.IGNORE_CASE).find(t)?.let {
            val answer = lastAnswer?.takeIf { a -> a.isNotBlank() } ?: return "There's nothing of mine to save yet."
            val category = MemoryCategory.named(it.groupValues[1]) ?: MemoryCategory.DOC
            m.add(category, answer, now())
            return "Saved as a ${category.spoken}."
        }
        return null
    }

    private fun addTask(p: Project, raw: String): String {
        val text = raw.trim().removePrefix("task ").trim('"', '\'')
        projects.addTask(p.id, text, now())
        currentId = p.id
        val open = projects.tasks(p.id).count { !it.done }
        return "Added \"$text\" to ${p.name}. $open open."
    }

    private fun finish(raw: String): String? {
        val words = norm(raw).split(' ').filter { it.length > 2 }.toSet()
        val pool = (listOfNotNull(current()) + projects.projects()).distinctBy { it.id }
        for (p in pool) {
            val task = projects.tasks(p.id).filter { !it.done }.maxByOrNull { task ->
                val tw = norm(task.text).split(' ').toSet()
                words.count { it in tw }
            }?.takeIf { task -> norm(task.text).split(' ').toSet().let { tw -> words.count { it in tw } } > 0 } ?: continue
            projects.setDone(task.id, true, now())
            currentId = p.id
            val left = projects.tasks(p.id).filter { !it.done }
            return "Marked \"${task.text}\" done. " +
                if (left.isEmpty()) "Everything on ${p.name} is finished." else "${left.size} left on ${p.name}: ${left.take(3).joinToString("; ") { it.text }}."
        }
        return null
    }

    /** "We were working on X. Done: a. Still open: b; c. Last decision: d." Nothing invented. */
    fun status(p: Project, lead: String = "${p.name}:"): String {
        val tasks = projects.tasks(p.id)
        val done = tasks.filter { it.done }
        val open = tasks.filter { !it.done }
        val decision = projects.decisions(p.id).lastOrNull()
        return buildString {
            append(lead)
            if (tasks.isEmpty()) append(" No tasks yet.")
            if (done.isNotEmpty()) append(" Done: ${done.takeLast(3).joinToString("; ") { it.text }}.")
            if (open.isNotEmpty()) append(" Still open: ${open.take(3).joinToString("; ") { it.text }}${if (open.size > 3) " and ${open.size - 3} more" else ""}.")
            else if (tasks.isNotEmpty()) append(" Nothing left open.")
            decision?.let { append(" Last decision: ${it.text}.") }
        }
    }

    /**
     * A few lines for the model, or null: what cfg told Geeg that matches the latest message, the
     * current project, and the older requests that have scrolled out of the recent turns.
     */
    fun context(conversation: List<ChatMessage>, recentTurns: Int = 8): String? {
        val latest = conversation.lastOrNull { it.role == ChatMessage.Role.USER }?.text.orEmpty()
        val lines = ArrayList<String>()
        val words = norm(latest).split(' ').filter { it.length > 3 }.toSet()
        if (memory != null) {
            val hits = memory.search(latest, 3).filterNot { Secrets.looksSecret(it.text) }
            memory.core().filter { c -> hits.none { it.id == c.id } && !Secrets.looksSecret(c.text) }.takeIf { it.isNotEmpty() }?.let { core ->
                lines += "About cfg: " + core.joinToString("; ") { it.text.take(80) }
            }
            if (hits.isNotEmpty()) {
                memory.used(hits.map { it.id })
                // What cfg said and what Geeg or the laptop noted are kept apart, so a guess is never passed off as cfg's word.
                // Newest first: when cfg changed something ("water every 4 days now"), the old note
                // can still match, and the model kept the first one it read (swarm batch 1, Dec 16).
                val (told, noted) = hits.sortedByDescending { it.updated }.partition { it.fromCfg }
                if (told.isNotEmpty()) lines += "What cfg told you before: " + told.joinToString("; ") { "(${it.category.spoken}) ${it.text.take(120)}" }
                if (noted.isNotEmpty()) lines += "What you noted yourself (less sure than cfg's own words): " + noted.joinToString("; ") { "(${it.category.spoken}) ${it.text.take(120)}" }
                if (hits.size > 1) lines += "These notes are newest first. If two disagree, the newest is right; if two could be different people or things, say which you mean or ask."
            }
        } else if (notes != null && words.isNotEmpty()) {
            val hits = notes.search(latest, 5).filter { n -> norm(n.text).split(' ').any { it in words } }.take(3)
            if (hits.isNotEmpty()) lines += "What cfg told you before: " + hits.joinToString("; ") { it.text.take(120) }
        }
        current()?.let { p ->
            val open = projects.tasks(p.id).filter { !it.done }.take(3)
            lines += "Current project: ${p.name}" + if (open.isEmpty()) "" else "; open: ${open.joinToString("; ") { it.text }}"
        }
        val older = conversation.dropLast(recentTurns).filter { it.role == ChatMessage.Role.USER }.takeLast(3)
        if (older.isNotEmpty()) lines += "Earlier in this conversation cfg asked: " + older.joinToString("; ") { it.text.take(80) }
        return lines.takeIf { it.isNotEmpty() }?.joinToString("\n")
    }

    private companion object {
        val FILES_FOR = Regex("^(?:show|open|list|get)(?: me)? (?:the |my )?(?:files|documents|project files) (?:for|in|of|on) (?:the )?(.+?)(?: project)?$", RegexOption.IGNORE_CASE)
        val FILES_OF = Regex("^(?:show|open|list)(?: me)? (?:the |my )?(.+?) (?:project )?(?:files|documents)$", RegexOption.IGNORE_CASE)
    }

    private fun norm(s: String) = s.lowercase().replace(Regex("[^\\p{L}\\p{N} ]"), " ").replace(Regex("\\s+"), " ").trim()
}
