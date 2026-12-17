package app.geeg.tools

import java.time.Clock
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * Pokémon GO events for the morning briefing (phase 13), from ScrapedDuck's public copy of
 * LeekDuck's event list. A time without "Z" is a local-time event: it runs at that clock time in
 * every time zone, so the best local time is that window wherever cfg is. A time with "Z" is one
 * global moment, given in Pacific time.
 */
object PogoEvents {
    const val URL = "https://raw.githubusercontent.com/bigfoott/ScrapedDuck/data/events.min.json"
    val PACIFIC: ZoneId = ZoneId.of("America/Los_Angeles")

    data class Item(val name: String, val type: String, val start: ZonedDateTime, val end: ZonedDateTime, val local: Boolean)

    /** Events running today or starting in the next [days] days, most time-critical first. */
    fun upcoming(json: String, clock: Clock, days: Long = 2): List<Item> {
        val zone = clock.zone
        val now = ZonedDateTime.now(clock)
        val horizon = now.toLocalDate().plusDays(days + 1).atStartOfDay(zone)
        val items = runCatching { Json.parseToJsonElement(json).jsonArray }.getOrNull() ?: return emptyList()
        return items.mapNotNull { e ->
            val o = e.jsonObject
            val startRaw = o["start"]?.jsonPrimitive?.contentOrNull ?: return@mapNotNull null
            val endRaw = o["end"]?.jsonPrimitive?.contentOrNull ?: return@mapNotNull null
            val local = !startRaw.endsWith("Z")
            val start = parse(startRaw, zone) ?: return@mapNotNull null
            val end = parse(endRaw, zone) ?: return@mapNotNull null
            Item(o["name"]?.jsonPrimitive?.contentOrNull ?: return@mapNotNull null, o["eventType"]?.jsonPrimitive?.contentOrNull ?: "event", start, end, local)
        }.filter { it.end.isAfter(now) && it.start.isBefore(horizon) }
            .sortedWith(compareBy<Item>({ rank(it.type) }, { it.start }))
    }

    private fun parse(raw: String, zone: ZoneId): ZonedDateTime? = runCatching {
        if (raw.endsWith("Z")) Instant.parse(raw).atZone(zone) else LocalDateTime.parse(raw.removeSuffix(".000")).atZone(zone)
    }.getOrNull()

    /** Short, timed events matter most in a briefing; week-long ones last. */
    private fun rank(type: String) = when (type) {
        "community-day", "raid-hour", "pokemon-spotlight-hour", "raid-day", "max-mondays", "pokestop-showcase" -> 0
        "raid-battles", "event", "research-day" -> 1
        else -> 2
    }

    /** "Ho-Oh Raid Hour, Wednesday 6 to 7 PM local time, which is 6 to 7 PM Pacific." */
    fun sentence(item: Item, clock: Clock): String {
        val today = ZonedDateTime.now(clock).toLocalDate()
        val started = !item.start.isAfter(ZonedDateTime.now(clock))
        fun day(t: ZonedDateTime) = when (t.toLocalDate()) {
            today -> "today"
            today.plusDays(1) -> "tomorrow"
            else -> t.format(DateTimeFormatter.ofPattern("EEEE", Locale.US))
        }
        fun hm(t: ZonedDateTime) = t.format(DateTimeFormatter.ofPattern(if (t.minute == 0) "h a" else "h:mm a", Locale.US))
        val pacStart = item.start.withZoneSameInstant(PACIFIC)
        val pacEnd = item.end.withZoneSameInstant(PACIFIC)
        return if (item.local) {
            // Same clock time everywhere: in Pacific it is that clock time too.
            val window = "${hm(item.start)} to ${hm(item.end)}"
            if (started) "${item.name}, on now until ${day(item.end)} ${hm(item.end)} local time"
            else if (item.start.toLocalDate() == item.end.toLocalDate()) "${item.name}, ${day(item.start)} $window local time, which is $window Pacific"
            else "${item.name}, from ${day(item.start)} ${hm(item.start)} local time (${hm(item.start)} Pacific)"
        } else {
            if (started) "${item.name}, on now until ${day(pacEnd)} ${hm(pacEnd)} Pacific"
            else "${item.name}, starts ${day(pacStart)} ${hm(pacStart)} Pacific"
        }
    }
}

class PogoEventsTool(private val http: Http, private val clock: Clock) : Tool {
    override val name = "pogo.events"
    override val group = ToolGroup.INFO
    override val description = "Pokémon GO events today and in the next two days, with times."
    override val params = emptyList<Param>()

    override suspend fun run(args: Map<String, String>): ToolResult {
        val body = http.get(PogoEvents.URL) ?: return ToolResult.failed("I couldn't get the Pokémon GO events.")
        val items = PogoEvents.upcoming(body, clock)
        if (items.isEmpty()) return ToolResult.done("No Pokémon GO events in the next two days.")
        val lines = items.map { PogoEvents.sentence(it, clock) }
        val spoken = "Pokémon GO: " + lines.take(MAX_SPOKEN).joinToString("; ") +
            (if (lines.size > MAX_SPOKEN) "; and ${lines.size - MAX_SPOKEN} more on screen." else ".")
        return ToolResult.done(spoken, lines.joinToString("\n"))
    }

    private companion object {
        const val MAX_SPOKEN = 3
    }
}
