package app.geeg.tools

import app.geeg.assist.AnswerCache
import app.geeg.assist.SearchGate
import app.geeg.playlist.MusicRequest
import java.time.Clock
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/** Wave 2 (needs the net or a confirmation): Spotify, web search, weather, calendar, calls and texts, notifications, notes. */
object Wave2 {
    fun tools(
        clock: Clock,
        music: MusicApp,
        http: Http,
        location: Location,
        calendar: Calendar,
        phone: Phone,
        notifications: Notifications,
        notes: NotesStore,
        cache: AnswerCache = AnswerCache(now = { clock.millis() }),
    ): List<Tool> = listOf(
        SpotifyPlay(music), WebSearchTool(http, cache), WeatherTool(http, location, cache),
        CalendarDay(calendar, clock), CalendarAdd(calendar, clock),
        CallTool(phone), TextTool(phone),
        NotificationsRead(notifications), NotificationReply(notifications), NotificationsClear(notifications),
        NoteSave(notes, clock), NoteFind(notes), NoteForget(notes),
        PogoEventsTool(http, clock),
    )
}

class SpotifyPlay(private val music: MusicApp) : Tool {
    override val name = "spotify.play"
    override val group = ToolGroup.MEDIA
    override val description = "Plays a song, artist, album or playlist in Spotify on this phone."
    override val params = listOf(Param("query", Param.Type.TEXT, "what to play, like \"Hey Jude Beatles\""))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val q = args.getValue("query")
        if (MusicRequest.parse(q) != null) return ToolResult.failed("Queues and playlists need Spotify linked first.")
        if (!music.playFromSearch(q)) return ToolResult.failed("Spotify isn't installed on this phone.")
        return if (music.playFirstSong(q)) ToolResult.done("Playing $q on Spotify.")
        else ToolResult.failed("I opened Spotify's search for $q, but couldn't start a song. Tap one to play it.")
    }
}

class WebSearchTool(private val http: Http, private val cache: AnswerCache) : Tool {
    override val name = "web.search"
    override val group = ToolGroup.INFO
    override val description = "Searches the web. Returns the top results with their links."
    override val params = listOf(Param("query", Param.Type.TEXT, "a short search query"))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val q = app.geeg.assist.QueryRewriter.clean(args.getValue("query"))
        cache.get("search $q")?.let { return ToolResult.done(it.answer, it.answer + "\n" + it.sources.joinToString("\n")) }
        val html = http.get(WebSearch.url(q)) ?: return ToolResult.failed("I couldn't reach the web.")
        val hits = WebSearch.parse(html)
        if (hits.isEmpty()) return ToolResult.failed("I found nothing for $q.")
        val top = hits.first()
        val spoken = top.snippet.ifBlank { top.title }.let { if (it.length > 220) it.take(220).substringBeforeLast(' ') + "…" else it }
        val screen = hits.joinToString("\n\n") { "${it.title}\n${it.snippet}\n${it.url}" }
        cache.put("search $q", spoken, hits.map { it.url }, SearchGate.decide(q).freshness)
        return ToolResult.done(spoken, screen)
    }
}

class WeatherTool(private val http: Http, private val location: Location, private val cache: AnswerCache) : Tool {
    override val name = "weather.get"
    override val group = ToolGroup.INFO
    override val description = "The weather now, today and tomorrow, here or in a named place."
    override val params = listOf(
        Param("place", Param.Type.TEXT, "a city; leave out for here", required = false),
        Param("when", Param.Type.CHOICE, "today or tomorrow", required = false, choices = listOf("today", "tomorrow")),
    )

    override suspend fun run(args: Map<String, String>): ToolResult {
        val tomorrow = args["when"] == "tomorrow"
        val key = "weather ${args["place"] ?: "here"} ${args["when"] ?: "today"}"
        cache.get(key)?.let { return ToolResult.done(it.answer) }
        val place = args["place"]?.let { name -> http.get(Weather.geocodeUrl(name))?.let(Weather::parsePlace) ?: return ToolResult.failed("I don't know where $name is.") }
            ?: location.lastKnown() ?: return ToolResult.failed("I don't know where you are. Say a city, or let Geeg use location.")
        val w = http.get(Weather.forecastUrl(place))?.let(Weather::parse) ?: return ToolResult.failed("I couldn't get the weather.")
        val where = args["place"]?.let { " in ${place.name}" } ?: ""
        val spoken = if (tomorrow && w.tomorrowHighF != null) {
            "Tomorrow$where: ${Weather.words(w.tomorrowCode ?: w.code)}, high ${w.tomorrowHighF}, low ${w.tomorrowLowF}."
        } else {
            "It's ${w.tempF} and ${Weather.words(w.code)}$where. High ${w.highF}, low ${w.lowF}" +
                (if (w.rainChance >= 30) ", ${w.rainChance} percent chance of rain." else ".")
        }
        cache.put(key, spoken, listOf("open-meteo.com"), SearchGate.Freshness.HOURLY)
        return ToolResult.done(spoken)
    }
}

class CalendarDay(private val calendar: Calendar, private val clock: Clock) : Tool {
    override val name = "calendar.day"
    override val group = ToolGroup.PEOPLE
    override val description = "What's on the calendar on a day."
    override val params = listOf(Param("date", Param.Type.TEXT, "today, tomorrow, or a date", required = false))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val today = LocalDate.now(clock)
        val day = args["date"]?.let { if (it.equals("today", true)) today else Dates.parse(it, today) } ?: today
        val zone = clock.zone
        val from = day.atStartOfDay(zone).toInstant().toEpochMilli()
        val to = day.plusDays(1).atStartOfDay(zone).toInstant().toEpochMilli()
        val events = calendar.between(from, to).sortedBy { it.startMillis }
        val label = when (day) { today -> "today"; today.plusDays(1) -> "tomorrow"; else -> day.format(DateTimeFormatter.ofPattern("EEEE, MMMM d", Locale.US)) }
        if (events.isEmpty()) return ToolResult.done("Nothing on the calendar $label.")
        val lines = events.map { e -> if (e.allDay) "${e.title}, all day" else "${e.title} at ${time(e.startMillis, zone)}" }
        val spoken = "${events.size} ${if (events.size == 1) "thing" else "things"} $label: " + lines.take(3).joinToString("; ") +
            (if (events.size > 3) "; and ${events.size - 3} more." else ".")
        return ToolResult.done(spoken, lines.joinToString("\n"))
    }

    private fun time(ms: Long, zone: ZoneId) = Instant.ofEpochMilli(ms).atZone(zone).toLocalTime().format(DateTimeFormatter.ofPattern("h:mm a", Locale.US))
}

class CalendarAdd(private val calendar: Calendar, private val clock: Clock) : Tool {
    override val name = "calendar.add"
    override val group = ToolGroup.PEOPLE
    override val description = "Adds an event to the calendar."
    override val params = listOf(
        Param("title", Param.Type.TEXT, "what"),
        Param("date", Param.Type.TEXT, "today, tomorrow, or a date"),
        Param("time", Param.Type.TEXT, "start time like 15:30 or 3:30 pm"),
        Param("minutes", Param.Type.INT, "how long", required = false),
    )
    override fun tier(args: Map<String, String>) = Tier.B

    override suspend fun run(args: Map<String, String>): ToolResult {
        val today = LocalDate.now(clock)
        val d = args.getValue("date").let { if (it.equals("today", true)) today else Dates.parse(it, today) } ?: return ToolResult.failed("I couldn't read that date.")
        val t = parseTime(args.getValue("time")) ?: return ToolResult.failed("I couldn't read that time.")
        val start = d.atTime(t).atZone(clock.zone).toInstant().toEpochMilli()
        val mins = args["minutes"]?.toLongOrNull()?.coerceIn(5, 24 * 60) ?: 60
        if (!calendar.add(args.getValue("title"), start, start + mins * 60_000)) return ToolResult.failed("Geeg needs calendar permission for that.")
        return ToolResult.done("Added ${args["title"]} on ${d.format(DateTimeFormatter.ofPattern("EEEE, MMMM d", Locale.US))} at ${t.format(DateTimeFormatter.ofPattern("h:mm a", Locale.US))}. Say \"delete it\" in the calendar app to undo.")
    }

    companion object {
        fun parseTime(s: String): LocalTime? {
            val m = Regex("""^(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$""", RegexOption.IGNORE_CASE).matchEntire(s.trim()) ?: return null
            val h = ToolRules.to24(m.groupValues[1].toInt(), m.groupValues[3]) ?: return null
            val min = m.groupValues[2].ifBlank { "0" }.toInt()
            return if (min in 0..59) LocalTime.of(h, min) else null
        }
    }
}

class CallTool(private val phone: Phone) : Tool {
    override val name = "phone.call"
    override val group = ToolGroup.PEOPLE
    override val description = "Calls a contact by name."
    override val params = listOf(Param("who", Param.Type.TEXT, "the contact's name"))
    override fun tier(args: Map<String, String>) = Tier.C

    override suspend fun prepare(args: Map<String, String>): Prepared {
        val who = args.getValue("who")
        val c = pick(who, phone.contacts()) ?: return Prepared.Stop(which(who, phone.contacts()))
        return Prepared.Ready(args + held(c), "Call ${c.name}? Yes or no?")
    }

    override suspend fun run(args: Map<String, String>): ToolResult {
        val who = args.getValue("who")
        val c = heldContact(args) ?: pick(who, phone.contacts()) ?: return ToolResult.failed(which(who, phone.contacts()))
        return if (phone.call(c.number)) ToolResult.done("Calling ${c.name}.") else ToolResult.failed("Geeg needs phone permission to call.")
    }
}

class TextTool(private val phone: Phone) : Tool {
    override val name = "phone.text"
    override val group = ToolGroup.PEOPLE
    override val description = "Sends a text message to a contact."
    override val params = listOf(Param("who", Param.Type.TEXT, "the contact's name"), Param("message", Param.Type.TEXT, "what to say"))
    override fun tier(args: Map<String, String>) = Tier.C

    override suspend fun prepare(args: Map<String, String>): Prepared {
        val who = args.getValue("who")
        val c = pick(who, phone.contacts()) ?: return Prepared.Stop(which(who, phone.contacts()))
        return Prepared.Ready(args + held(c), "Text ${c.name}: \"${args.getValue("message")}\". Yes or no?")
    }

    override suspend fun run(args: Map<String, String>): ToolResult {
        val who = args.getValue("who")
        val c = heldContact(args) ?: pick(who, phone.contacts()) ?: return ToolResult.failed(which(who, phone.contacts()))
        return if (phone.text(c.number, args.getValue("message"))) ToolResult.done("Sent to ${c.name}.") else ToolResult.failed("Geeg needs SMS permission to text.")
    }
}

/** The contact chosen at the read-back, carried to the yes so the target can't change in between. */
private fun held(c: Contact) = mapOf("_name" to c.name, "_number" to c.number)
private fun heldContact(args: Map<String, String>): Contact? = args["_number"]?.let { Contact(args["_name"] ?: it, it) }

private fun pick(who: String, contacts: List<Contact>): Contact? = ContactMatcher.find(who, contacts).distinctBy { it.number }.singleOrNull()

private fun which(who: String, contacts: List<Contact>): String {
    val found = ContactMatcher.find(who, contacts).distinctBy { it.name }
    return if (found.size > 1) "Which ${who}: ${found.take(3).joinToString(" or ") { it.name }}?" else "I don't have $who in your contacts."
}

class NotificationsRead(private val n: Notifications) : Tool {
    override val name = "notifications.read"
    override val group = ToolGroup.PEOPLE
    override val description = "Reads the newest notifications."
    override val params = listOf(Param("count", Param.Type.INT, "how many", required = false))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val all = n.current().filter { it.app !in BLOCKED }
        if (all.isEmpty()) return ToolResult.done("No notifications.")
        val k = args["count"]?.toIntOrNull()?.coerceIn(1, 10) ?: 3
        val lines = all.map { "${it.app}: ${it.title}${if (it.text.isBlank()) "" else " — ${it.text}"}" }
        return ToolResult.done("${all.size} notifications. " + lines.take(k).joinToString(". ") + ".", lines.joinToString("\n"))
    }

    companion object {
        /** Apps never read aloud. */
        val BLOCKED = setOf("Android System", "Geeg")
    }
}

class NotificationReply(private val n: Notifications) : Tool {
    override val name = "notifications.reply"
    override val group = ToolGroup.PEOPLE
    override val description = "Replies to a message notification: the newest one, or the one from the person named."
    override val params = listOf(
        Param("message", Param.Type.TEXT, "the reply"),
        Param("who", Param.Type.TEXT, "who to reply to, when a name was said", required = false),
    )
    override fun tier(args: Map<String, String>) = Tier.C

    /** Picks the message now, so the read-back names it and a newer message can't take its place before the yes. */
    override suspend fun prepare(args: Map<String, String>): Prepared {
        val open = n.current().filter { it.canReply }
        val who = args["who"]
        val target = if (who == null) {
            open.firstOrNull() ?: return Prepared.Stop("There's nothing I can reply to.")
        } else {
            val want = AppMatcher.norm(who)
            val from = open.filter { m -> AppMatcher.norm(m.title).let { t -> t == want || t.split(' ').contains(want) || t.startsWith("$want ") } }
            val senders = from.distinctBy { it.app to it.title }
            when {
                senders.isEmpty() -> return Prepared.Stop("I don't see a message from $who that I can reply to.")
                senders.size > 1 -> return Prepared.Stop("Which $who: ${senders.take(3).joinToString(" or ") { "${it.title} on ${it.app}" }}?")
                else -> from.first()
            }
        }
        return Prepared.Ready(
            args + mapOf("_key" to target.key, "_title" to target.title),
            "Reply to ${target.title} on ${target.app}: \"${args.getValue("message")}\". Yes or no?",
        )
    }

    override suspend fun run(args: Map<String, String>): ToolResult {
        val key = args["_key"]
        val title = args["_title"]
        if (key != null && title != null) {
            return if (n.reply(key, args.getValue("message"))) ToolResult.done("Replied to $title.") else ToolResult.failed("That reply didn't go through.")
        }
        // Never reached through the gate (it always prepares first); a named reply is not guessed here.
        if (args["who"] != null) return ToolResult.failed("I couldn't check who that reply was for, so I didn't send it.")
        val target = n.current().firstOrNull { it.canReply } ?: return ToolResult.failed("There's nothing I can reply to.")
        return if (n.reply(target.key, args.getValue("message"))) ToolResult.done("Replied to ${target.title}.") else ToolResult.failed("That reply didn't go through.")
    }
}

class NotificationsClear(private val n: Notifications) : Tool {
    override val name = "notifications.clear"
    override val group = ToolGroup.PEOPLE
    override val description = "Clears all notifications."
    override val params = emptyList<Param>()
    override fun tier(args: Map<String, String>) = Tier.B
    override suspend fun run(args: Map<String, String>) =
        if (n.dismissAll()) ToolResult.done("Cleared.") else ToolResult.failed("Geeg needs notification access for that.")
}

class NoteSave(private val notes: NotesStore, private val clock: Clock) : Tool {
    override val name = "note.save"
    override val group = ToolGroup.MEMORY_FILES
    override val description = "Remembers a note or fact for later. Kept on the phone only."
    override val params = listOf(Param("text", Param.Type.TEXT, "what to remember"))
    override suspend fun run(args: Map<String, String>): ToolResult {
        // cfg, Dec 16: secrets such as PINs and passwords are never stored.
        if (app.geeg.mind.Secrets.looksSecret(args.getValue("text"))) return ToolResult.done(app.geeg.mind.Secrets.REFUSAL)
        notes.add(args.getValue("text"), clock.millis())
        return ToolResult.done("Got it, I'll remember that.")
    }
}

class NoteFind(private val notes: NotesStore) : Tool {
    override val name = "note.find"
    override val group = ToolGroup.MEMORY_FILES
    override val description = "Finds saved notes about something."
    override val params = listOf(Param("query", Param.Type.TEXT, "what to look for", required = false))
    override suspend fun run(args: Map<String, String>): ToolResult {
        val found = (args["query"]?.let { notes.search(it) } ?: notes.recent()).filterNot { app.geeg.mind.Secrets.looksSecret(it.text) }
        if (found.isEmpty()) return ToolResult.done("I don't have anything saved about that.")
        return ToolResult.done(found.first().text, found.joinToString("\n") { "• ${it.text}" })
    }
}

class NoteForget(private val notes: NotesStore) : Tool {
    override val name = "note.forget"
    override val group = ToolGroup.MEMORY_FILES
    override val description = "Deletes a saved note."
    override val params = listOf(Param("query", Param.Type.TEXT, "which note"))
    override fun tier(args: Map<String, String>) = Tier.C
    override suspend fun prepare(args: Map<String, String>): Prepared {
        val n = notes.search(args.getValue("query"), 1).firstOrNull() ?: return Prepared.Stop("I couldn't find a note about ${args.getValue("query")}.")
        return Prepared.Ready(args + mapOf("_id" to n.id.toString(), "_text" to n.text), "Forget this note: \"${n.text}\"? Yes or no?")
    }

    override suspend fun run(args: Map<String, String>): ToolResult {
        val id = args["_id"]?.toLongOrNull()
        if (id != null) {
            return if (notes.delete(id)) ToolResult.done("Forgot: ${args["_text"].orEmpty()}. $FORGOT_NOTE") else ToolResult.failed("That note was already gone.")
        }
        val n = notes.search(args.getValue("query"), 1).firstOrNull() ?: return ToolResult.failed("I couldn't find that note.")
        notes.delete(n.id)
        return ToolResult.done("Forgot: ${n.text}. $FORGOT_NOTE")
    }
}

/** In-memory notes, used in tests and as the store's search logic reference. */
class MemoryNotes : NotesStore {
    private val list = ArrayList<Note>()
    private var next = 1L
    override fun add(text: String, at: Long): Long = next++.also { list += Note(it, text, at) }
    override fun search(query: String, limit: Int): List<Note> = rank(list, query, limit)
    override fun recent(limit: Int) = list.sortedByDescending { it.savedAt }.take(limit)
    override fun delete(id: Long) = list.removeIf { it.id == id }

    companion object {
        /** Most matching words first, then newest. Shared with the SQLite store. */
        fun rank(all: List<Note>, query: String, limit: Int): List<Note> {
            val words = AppMatcher.norm(query).split(' ').filter { it.length > 2 && it !in STOP }
            if (words.isEmpty()) return all.sortedByDescending { it.savedAt }.take(limit)
            return all.map { n -> n to words.count { it in AppMatcher.norm(n.text) } }.filter { it.second > 0 }
                .sortedWith(compareByDescending<Pair<Note, Int>> { it.second }.thenByDescending { it.first.savedAt })
                .take(limit).map { it.first }
        }

        val STOP = setOf("the", "and", "what", "about", "did", "say", "where", "when", "who", "how", "for", "you", "that", "this", "with", "was", "are", "remember", "note", "notes")
    }
}

/** Said after a forget, so cfg knows what it covers (cfg chose "Hide them", Dec 16): the note is deleted, chat lines are hidden, not erased. */
const val FORGOT_NOTE = "I won't bring it up from our old chats either; the chat history itself isn't erased."
