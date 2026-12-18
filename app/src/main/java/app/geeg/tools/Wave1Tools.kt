package app.geeg.tools

import java.time.Clock
import java.time.LocalDate
import java.time.MonthDay
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale

/** Wave 1 (offline, near-certain): time, calculator, timers and alarms, apps, device, media, clipboard, status, routines. */
object Wave1 {
    fun tools(
        clock: Clock,
        alarms: Alarms,
        apps: Apps,
        device: Device,
        media: Media,
        clipboard: Clipboard,
        status: PhoneStatus,
        routines: Routines,
        /** Other names an app may be asked for by (the agent switch); see [AppOpen]. */
        otherAppNames: ((String, List<InstalledApp>) -> NamedApp?)? = null,
    ): List<Tool> = listOf(
        TimeNow(clock), DaysUntil(clock), DateMath(clock), TextCount, CalcEval, CalcConvert,
        TimerSet(alarms), AlarmSet(alarms), AlarmShow(alarms),
        AppOpen(apps, otherAppNames), AppClose(apps),
        DeviceToggle(device), DeviceLevel(device),
        MediaKey(media), MediaNowPlaying(media),
        ClipboardRead(clipboard), ClipboardWrite(clipboard),
        StatusGet(status),
        RoutineRun(routines),
    )
}

// ---------- time ----------

class TimeNow(private val clock: Clock) : Tool {
    override val name = "time.now"
    override val group = ToolGroup.TIME_MATH
    override val description = "The current time and date, here or in a city."
    override val params = listOf(Param("place", Param.Type.TEXT, "a city or time zone", required = false))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val place = args["place"]
        val zone = if (place == null) clock.zone else Zones.find(place) ?: return ToolResult.failed("I don't know the time zone for $place.")
        val now = ZonedDateTime.now(clock.withZone(zone))
        val time = now.format(DateTimeFormatter.ofPattern("h:mm a", Locale.US))
        val date = now.format(DateTimeFormatter.ofPattern("EEEE, MMMM d", Locale.US))
        return ToolResult.done(if (place == null) "It's $time, $date." else "It's $time in ${place.trim()}, $date.")
    }
}

class DaysUntil(private val clock: Clock) : Tool {
    override val name = "time.days_until"
    override val group = ToolGroup.TIME_MATH
    override val description = "Days from today until a date, like \"December 25\" or \"2027-03-01\" or \"christmas\"."
    override val params = listOf(Param("date", Param.Type.TEXT, "the date"))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val today = LocalDate.now(clock)
        val target = Dates.parse(args.getValue("date"), today) ?: return ToolResult.failed("I couldn't read that date.")
        val days = ChronoUnit.DAYS.between(today, target)
        return ToolResult.done(
            when (days) {
                0L -> "That's today."
                1L -> "That's tomorrow."
                else -> "$days days, on ${target.format(DateTimeFormatter.ofPattern("EEEE, MMMM d", Locale.US))}."
            },
        )
    }
}

object Zones {
    private val cities = mapOf(
        "new york" to "America/New_York", "nyc" to "America/New_York", "los angeles" to "America/Los_Angeles",
        "la" to "America/Los_Angeles", "san francisco" to "America/Los_Angeles", "seattle" to "America/Los_Angeles",
        "pacific" to "America/Los_Angeles", "chicago" to "America/Chicago", "central" to "America/Chicago",
        "denver" to "America/Denver", "phoenix" to "America/Phoenix", "eastern" to "America/New_York",
        "mountain" to "America/Denver", "london" to "Europe/London", "paris" to "Europe/Paris", "berlin" to "Europe/Berlin",
        "madrid" to "Europe/Madrid", "rome" to "Europe/Rome", "tokyo" to "Asia/Tokyo", "seoul" to "Asia/Seoul",
        "beijing" to "Asia/Shanghai", "shanghai" to "Asia/Shanghai", "hong kong" to "Asia/Hong_Kong",
        "manila" to "Asia/Manila", "sydney" to "Australia/Sydney", "dubai" to "Asia/Dubai", "mumbai" to "Asia/Kolkata",
        "delhi" to "Asia/Kolkata", "india" to "Asia/Kolkata", "mexico city" to "America/Mexico_City",
        "toronto" to "America/Toronto", "honolulu" to "Pacific/Honolulu", "hawaii" to "Pacific/Honolulu", "utc" to "UTC",
    )

    fun find(place: String): ZoneId? {
        val p = place.lowercase().trim().removeSuffix(" time")
        cities[p]?.let { return ZoneId.of(it) }
        return ZoneId.getAvailableZoneIds().firstOrNull { id -> id.substringAfterLast('/').replace('_', ' ').equals(p, true) }
            ?.let(ZoneId::of)
    }
}

object Dates {
    private val named = mapOf(
        "christmas" to MonthDay.of(12, 25), "new year" to MonthDay.of(1, 1), "new years" to MonthDay.of(1, 1),
        "halloween" to MonthDay.of(10, 31), "valentines" to MonthDay.of(2, 14), "valentine's day" to MonthDay.of(2, 14),
        "independence day" to MonthDay.of(7, 4), "july 4th" to MonthDay.of(7, 4),
    )
    private val formats = listOf("MMMM d", "MMM d", "MMMM d yyyy", "MMM d yyyy", "yyyy-MM-dd", "M/d/yyyy", "M/d")

    fun parse(text: String, today: LocalDate): LocalDate? {
        val t = text.lowercase().trim().removeSuffix("?").replace(Regex("""(\d)(st|nd|rd|th)\b"""), "$1").replace(",", "")
        if (t == "tomorrow") return today.plusDays(1)
        named[t.removeSuffix(" day")]?.let { return next(it, today) }
        for (f in formats) {
            val fmt = DateTimeFormatter.ofPattern(f, Locale.US)
            runCatching { return LocalDate.parse(t.replaceFirstChar { it.uppercase() }, fmt) }
            if ("y" !in f) runCatching { return next(MonthDay.parse(t.replaceFirstChar { it.uppercase() }, fmt), today) }
        }
        return null
    }

    private fun next(md: MonthDay, today: LocalDate): LocalDate {
        val d = md.atYear(today.year)
        return if (d.isBefore(today)) md.atYear(today.year + 1) else d
    }
}

// ---------- maths ----------

object CalcEval : Tool {
    override val name = "calc.eval"
    override val group = ToolGroup.TIME_MATH
    override val description = "Exact arithmetic. Write the maths as an expression, like 12*4.5 or 20 percent of 80."
    override val params = listOf(Param("expression", Param.Type.TEXT, "the maths"))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val x = Calculator.eval(args.getValue("expression")) ?: return ToolResult.failed("I couldn't work that out.")
        return ToolResult.done("That's ${Calculator.format(x)}.")
    }
}

object CalcConvert : Tool {
    override val name = "calc.convert"
    override val group = ToolGroup.TIME_MATH
    override val description = "Converts units: length, weight, volume, speed and temperature (c, f, k)."
    override val params = listOf(
        Param("value", Param.Type.NUMBER, "the number"),
        Param("from", Param.Type.TEXT, "unit, like miles or lb or f"),
        Param("to", Param.Type.TEXT, "unit, like km or kg or c"),
    )

    override suspend fun run(args: Map<String, String>): ToolResult {
        val v = args.getValue("value").toDouble()
        val r = Calculator.convert(v, args.getValue("from"), args.getValue("to"))
            ?: return ToolResult.failed("I can't convert ${args["from"]} to ${args["to"]}.")
        return ToolResult.done("${Calculator.format(v)} ${args["from"]} is ${Calculator.format(Math.round(r * 100) / 100.0)} ${args["to"]}.")
    }
}

// ---------- timers and alarms ----------

class TimerSet(private val alarms: Alarms) : Tool {
    override val name = "timer.set"
    override val group = ToolGroup.TIME_MATH
    override val description = "Starts a countdown timer."
    override val params = listOf(
        Param("seconds", Param.Type.INT, "length in seconds"),
        Param("label", Param.Type.TEXT, "what it's for", required = false),
    )

    override suspend fun run(args: Map<String, String>): ToolResult {
        val s = args.getValue("seconds").toLong()
        if (s !in 1..MAX_SECONDS) return ToolResult.failed("Timers can run from 1 second to 24 hours.")
        alarms.setTimer(s, args["label"])
        return ToolResult.done("Timer set for ${spokenDuration(s)}.")
    }

    companion object {
        const val MAX_SECONDS = 24L * 3600
        fun spokenDuration(s: Long): String {
            val h = s / 3600
            val m = s % 3600 / 60
            val sec = s % 60
            return listOfNotNull(
                h.takeIf { it > 0 }?.let { "$it hour${if (it > 1) "s" else ""}" },
                m.takeIf { it > 0 }?.let { "$it minute${if (it > 1) "s" else ""}" },
                sec.takeIf { it > 0 }?.let { "$it second${if (it > 1) "s" else ""}" },
            ).joinToString(" ")
        }
    }
}

class AlarmSet(private val alarms: Alarms) : Tool {
    override val name = "alarm.set"
    override val group = ToolGroup.TIME_MATH
    override val description = "Sets an alarm at a time of day (24-hour hour and minute)."
    override val params = listOf(
        Param("hour", Param.Type.INT, "0 to 23"),
        Param("minute", Param.Type.INT, "0 to 59"),
        Param("label", Param.Type.TEXT, "what it's for", required = false),
    )

    override suspend fun run(args: Map<String, String>): ToolResult {
        val h = args.getValue("hour").toInt()
        val m = args.getValue("minute").toInt()
        if (h !in 0..23 || m !in 0..59) return ToolResult.failed("That isn't a time I can set.")
        alarms.setAlarm(h, m, args["label"])
        val shown = java.time.LocalTime.of(h, m).format(DateTimeFormatter.ofPattern("h:mm a", Locale.US))
        return ToolResult.done("Alarm set for $shown.")
    }
}

class AlarmShow(private val alarms: Alarms) : Tool {
    override val name = "alarm.show"
    override val group = ToolGroup.TIME_MATH
    override val description = "Opens the list of alarms."
    override val params = emptyList<Param>()
    override suspend fun run(args: Map<String, String>): ToolResult {
        alarms.showAlarms()
        return ToolResult.done("Here are your alarms.")
    }
}

// ---------- apps ----------

/** Finds an installed app from a spoken name: exact, then starts-with, then all words, then close spelling. */
object AppMatcher {
    fun find(spoken: String, apps: List<InstalledApp>): List<InstalledApp> {
        val q = norm(spoken)
        if (q.isEmpty()) return emptyList()
        apps.filter { norm(it.label) == q }.takeIf { it.isNotEmpty() }?.let { return it }
        apps.filter { norm(it.label).startsWith(q) }.takeIf { it.isNotEmpty() }?.let { return it }
        val words = q.split(' ')
        apps.filter { a -> words.all { w -> w in norm(a.label) } }.takeIf { it.isNotEmpty() }?.let { return it }
        val best = apps.map { it to distance(norm(it.label), q) }.minByOrNull { it.second } ?: return emptyList()
        return if (best.second <= maxOf(1, q.length / 4)) listOf(best.first) else emptyList()
    }

    fun norm(s: String) = s.lowercase().replace(Regex("""[^a-z0-9 ]"""), "").replace(Regex("""\s+"""), " ").trim()

    fun distance(a: String, b: String): Int {
        val d = IntArray(b.length + 1) { it }
        for (i in 1..a.length) {
            var prev = d[0]
            d[0] = i
            for (j in 1..b.length) {
                val tmp = d[j]
                d[j] = minOf(d[j] + 1, d[j - 1] + 1, prev + if (a[i - 1] == b[j - 1]) 0 else 1)
                prev = tmp
            }
        }
        return d[b.length]
    }
}

class AppOpen(
    private val apps: Apps,
    /**
     * Other names an app may be asked for by, tried when no app is shown under exactly that name:
     * what it is for ("email") and its real name where the phone shows another ("youtube" for "yt").
     */
    private val otherNames: ((String, List<InstalledApp>) -> NamedApp?)? = null,
) : Tool {
    override val name = "app.open"
    override val group = ToolGroup.PHONE
    override val description = "Opens an app on the phone by its name."
    override val params = listOf(Param("name", Param.Type.TEXT, "the app's name"))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val name = args.getValue("name")
        val installed = apps.installed()
        if (installed.none { AppMatcher.norm(it.label) == AppMatcher.norm(name) }) {
            otherNames?.invoke(name, installed)?.let { found ->
                return if (apps.launch(found.app.packageName)) ToolResult.done("Opening ${found.say}.") else ToolResult.failed("${found.say} wouldn't open.")
            }
        }
        val found = AppMatcher.find(name, installed)
        return when {
            found.isEmpty() -> ToolResult.failed("I can't find an app called $name.")
            found.size > 1 && found.map { it.label.lowercase() }.distinct().size > 1 ->
                ToolResult.failed("Which one: ${found.take(3).joinToString(" or ") { it.label }}?")
            apps.launch(found.first().packageName) -> ToolResult.done("Opening ${found.first().label}.")
            else -> ToolResult.failed("${found.first().label} wouldn't open.")
        }
    }
}

class AppClose(private val apps: Apps) : Tool {
    override val name = "app.close"
    override val group = ToolGroup.PHONE
    override val description = "Closes (force-stops) an app."
    override val params = listOf(Param("name", Param.Type.TEXT, "the app's name"))
    override fun tier(args: Map<String, String>) = Tier.B

    override suspend fun run(args: Map<String, String>): ToolResult {
        val name = args.getValue("name")
        val found = AppMatcher.find(name, apps.installed()).singleOrNull()
            ?: return ToolResult.failed("I'm not sure which app you mean by $name.")
        // Its own package, under whichever name this build is installed (app.geeg, or app.geegee for Geegee).
        if (found.packageName == SELF || found.packageName == RootShell.pkg) return ToolResult.failed("I can't close myself.")
        return if (apps.forceStop(found.packageName)) ToolResult.done("Closed ${found.label}.")
        else ToolResult.failed("Closing apps needs root, and it isn't available.")
    }

    companion object { const val SELF = "app.geeg" }
}

// ---------- device ----------

class DeviceToggle(private val device: Device) : Tool {
    override val name = "device.toggle"
    override val group = ToolGroup.PHONE
    override val description = "Turns a phone setting on or off."
    override val params = listOf(
        Param("setting", Param.Type.CHOICE, "which setting", choices = SETTINGS),
        Param("state", Param.Type.CHOICE, "on or off", choices = listOf("on", "off")),
    )

    /** Wi-Fi or airplane mode off can cut Geeg off, so they come with an undo line. */
    override fun tier(args: Map<String, String>) =
        if (args["state"] == "off" && args["setting"] == "wifi" || args["state"] == "on" && args["setting"] == "airplane") Tier.B else Tier.A

    override suspend fun run(args: Map<String, String>): ToolResult {
        val s = args.getValue("setting")
        val on = args.getValue("state") == "on"
        val label = LABELS.getValue(s)
        if (!device.toggle(s, on)) return ToolResult.failed("I couldn't change $label. It may need root or a permission.")
        val undo = if (tier(args) == Tier.B) " Say \"turn $label ${if (on) "off" else "on"}\" to undo." else ""
        return ToolResult.done("$label ${if (on) "on" else "off"}.$undo".replaceFirstChar { it.uppercase() })
    }

    companion object {
        val SETTINGS = listOf("wifi", "bluetooth", "flashlight", "dnd", "airplane")
        val LABELS = mapOf("wifi" to "Wi-Fi", "bluetooth" to "Bluetooth", "flashlight" to "flashlight", "dnd" to "Do Not Disturb", "airplane" to "airplane mode")
    }
}

class DeviceLevel(private val device: Device) : Tool {
    override val name = "device.level"
    override val group = ToolGroup.PHONE
    override val description = "Sets brightness or media volume: a percent 0-100, or up or down."
    override val params = listOf(
        Param("setting", Param.Type.CHOICE, "which", choices = listOf("brightness", "volume")),
        Param("percent", Param.Type.TEXT, "0 to 100, or up, or down"),
    )

    override suspend fun run(args: Map<String, String>): ToolResult {
        val s = args.getValue("setting")
        val p = args.getValue("percent").lowercase()
        val (pct, step) = when (p) {
            "up" -> null to 1
            "down" -> null to -1
            else -> (p.toIntOrNull()?.takeIf { it in 0..100 } ?: return ToolResult.failed("Give me a number from 0 to 100.")) to 0
        }
        val now = device.level(s, pct, step) ?: return ToolResult.failed("I couldn't change the $s.")
        return ToolResult.done("${s.replaceFirstChar { it.uppercase() }} at $now percent.")
    }
}

// ---------- media ----------

class MediaKey(private val media: Media) : Tool {
    override val name = "media.key"
    override val group = ToolGroup.MEDIA
    override val description = "Controls whatever is playing: play, pause, next, previous."
    override val params = listOf(Param("key", Param.Type.CHOICE, "which", choices = listOf("play", "pause", "next", "previous")))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val k = args.getValue("key")
        if (!media.key(k)) return ToolResult.failed("Nothing is playing.")
        return ToolResult.done(mapOf("play" to "Playing.", "pause" to "Paused.", "next" to "Skipped.", "previous" to "Going back.").getValue(k))
    }
}

class MediaNowPlaying(private val media: Media) : Tool {
    override val name = "media.now_playing"
    override val group = ToolGroup.MEDIA
    override val description = "Says what song is playing."
    override val params = emptyList<Param>()
    override suspend fun run(args: Map<String, String>): ToolResult {
        val np = media.nowPlaying() ?: return ToolResult.failed("I can't tell what's playing.")
        return ToolResult.done("That's $np.")
    }
}

// ---------- clipboard ----------

class ClipboardRead(private val clipboard: Clipboard) : Tool {
    override val name = "clipboard.read"
    override val group = ToolGroup.PHONE
    override val description = "Reads what is copied."
    override val params = emptyList<Param>()
    override suspend fun run(args: Map<String, String>): ToolResult {
        val t = clipboard.read()?.takeIf { it.isNotBlank() } ?: return ToolResult.failed("The clipboard is empty.")
        val short = if (t.length > 200) t.take(200) + "…" else t
        return ToolResult.done("It says: $short", t)
    }
}

class ClipboardWrite(private val clipboard: Clipboard) : Tool {
    override val name = "clipboard.write"
    override val group = ToolGroup.PHONE
    override val description = "Copies text to the clipboard."
    override val params = listOf(Param("text", Param.Type.TEXT, "what to copy"))
    override suspend fun run(args: Map<String, String>): ToolResult {
        clipboard.write(args.getValue("text"))
        return ToolResult.done("Copied.")
    }
}

// ---------- status ----------

class StatusGet(private val status: PhoneStatus) : Tool {
    override val name = "status.get"
    override val group = ToolGroup.PHONE
    override val description = "Phone status: battery, storage or network."
    override val params = listOf(Param("what", Param.Type.CHOICE, "which", choices = listOf("battery", "storage", "network")))

    override suspend fun run(args: Map<String, String>): ToolResult = when (args.getValue("what")) {
        "battery" -> status.batteryPercent()?.let {
            ToolResult.done("Battery is at $it percent${if (status.charging()) " and charging" else ""}.")
        } ?: ToolResult.failed("I can't read the battery.")
        "storage" -> {
            val free = status.freeStorageBytes()
            val total = status.totalStorageBytes()
            if (free == null || total == null) ToolResult.failed("I can't read the storage.")
            else ToolResult.done("${gb(free)} GB free of ${gb(total)} GB.")
        }
        else -> ToolResult.done(if (status.online()) "You're online." else "You're offline.")
    }

    private fun gb(b: Long) = Math.round(b / 1e9 * 10) / 10.0
}

// ---------- routines ----------

/**
 * Named lists of tool calls ("goodnight" = Do Not Disturb on, brightness 10, alarm 7:00). Each step
 * goes through [ToolRunner.runCall], so a risky step still asks. Built-ins can be changed later.
 */
class Routines(
    private val steps: Map<String, List<ToolCall>> = DEFAULTS,
    /** Where cfg's own routines are kept (base memory "D": reusable workflows). */
    private val store: RoutineStore = RoutineStore.InMemory(),
) {
    private val saved: MutableMap<String, List<ToolCall>> = runCatching { store.load() }.getOrDefault(emptyMap()).toMutableMap()

    fun find(name: String): List<ToolCall>? {
        val n = key(name)
        return synchronized(saved) { saved.entries.firstOrNull { key(it.key) == n }?.value }
            ?: steps.entries.firstOrNull { key(it.key) == n }?.value
    }

    val names: Set<String> get() = steps.keys + synchronized(saved) { saved.keys }

    /** Saves [calls] as cfg's routine [name] (replacing one with that name). */
    fun save(name: String, calls: List<ToolCall>) {
        synchronized(saved) {
            saved.keys.filter { key(it) == key(name) }.forEach(saved::remove)
            saved[name] = calls
            runCatching { store.save(saved.toMap()) }
        }
    }

    private fun key(name: String) = AppMatcher.norm(name).replace(" ", "")

    /** Set by the container once the runner exists (the routine tool runs other tools). */
    var runner: ToolRunner? = null

    companion object {
        val DEFAULTS = mapOf(
            "goodnight" to listOf(
                ToolCall("device.toggle", mapOf("setting" to "dnd", "state" to "on")),
                ToolCall("device.level", mapOf("setting" to "brightness", "percent" to "10")),
            ),
            // Phase 13 morning briefing: the time, the weather, the day and Pokémon GO events.
            "good morning" to listOf(
                ToolCall("device.toggle", mapOf("setting" to "dnd", "state" to "off")),
                ToolCall("time.now"),
                ToolCall("weather.get"),
                ToolCall("calendar.day"),
                ToolCall("pogo.events"),
            ),
        )
    }
}

/** Keeps cfg's own routines: one line per step, `name<TAB>tool<TAB>k=v&k=v` (URL-encoded). */
interface RoutineStore {
    fun load(): Map<String, List<ToolCall>>
    fun save(routines: Map<String, List<ToolCall>>)

    class InMemory : RoutineStore {
        private var lines = emptyList<String>()
        override fun load() = decode(lines)
        override fun save(routines: Map<String, List<ToolCall>>) { lines = encode(routines) }
    }

    class InFile(private val file: java.io.File) : RoutineStore {
        override fun load() = if (file.exists()) decode(file.readLines()) else emptyMap()
        override fun save(routines: Map<String, List<ToolCall>>) = file.writeText(encode(routines).joinToString("\n"))
    }

    companion object {
        private fun enc(s: String) = java.net.URLEncoder.encode(s, "UTF-8")
        private fun dec(s: String) = java.net.URLDecoder.decode(s, "UTF-8")

        fun encode(routines: Map<String, List<ToolCall>>): List<String> = routines.flatMap { (name, calls) ->
            calls.map { c -> listOf(enc(name), enc(c.tool), c.args.entries.joinToString("&") { "${enc(it.key)}=${enc(it.value)}" }).joinToString("\t") }
        }

        fun decode(lines: List<String>): Map<String, List<ToolCall>> {
            val out = LinkedHashMap<String, MutableList<ToolCall>>()
            for (line in lines) {
                val parts = line.split('\t')
                if (parts.size < 2) continue
                val args = parts.getOrNull(2).orEmpty().split('&').filter { it.contains('=') }
                    .associate { dec(it.substringBefore('=')) to dec(it.substringAfter('=')) }
                out.getOrPut(dec(parts[0])) { mutableListOf() } += ToolCall(dec(parts[1]), args)
            }
            return out
        }
    }
}

class RoutineRun(private val routines: Routines) : Tool {
    override val name = "routine.run"
    override val group = ToolGroup.PHONE
    override val description = "Runs a named routine: ${Routines.DEFAULTS.keys.joinToString(", ")}."
    override val params = listOf(Param("name", Param.Type.TEXT, "the routine"))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val name = args.getValue("name")
        val steps = routines.find(name) ?: return ToolResult.failed("I don't have a routine called $name yet. Do the steps one by one, then say: save that as a routine called $name.")
        val runner = routines.runner ?: return ToolResult.failed("Routines aren't ready yet.")
        val said = ArrayList<String>()
        for ((i, step) in steps.withIndex()) {
            when (val o = runner.runCall(step)) {
                is ToolRunner.Outcome.Ran -> said += o.result.spoken
                is ToolRunner.Outcome.NeedsYes -> {
                    // The steps after the question wait for its answer instead of being dropped.
                    runner.afterAnswer(steps.drop(i + 1))
                    return ToolResult.done((said + o.question).joinToString(" "))
                }
                is ToolRunner.Outcome.Cancelled -> said += o.spoken
                else -> Unit
            }
        }
        return ToolResult.done(said.joinToString(" ").ifBlank { "Done." })
    }
}
