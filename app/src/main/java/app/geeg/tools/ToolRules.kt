package app.geeg.tools

/**
 * The fast rule table: common requests become a tool call with no model run (instant, and right
 * every time). Anything it doesn't recognise goes to the model with one group's tools.
 */
class ToolRules(
    /** True while the agent switch is on (ordinary speech for apps, music and videos; app.geeg.agent). */
    private val agent: () -> Boolean = { false },
    /** The apps on the phone, for a request that names one. */
    private val apps: () -> List<InstalledApp> = { emptyList() },
) {

    private data class Rule(val pattern: Regex, val build: (MatchResult) -> ToolCall?)

    private fun rule(p: String, build: (MatchResult) -> ToolCall?) = Rule(Regex(p, RegexOption.IGNORE_CASE), build)

    /** Timers and alarms, which also take their numbers in words (the rule after them in the table). */
    private val time: List<Rule> = listOf(
        rule("""^(set (a |an )?)?timer (for )?(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)( called (.+))?$""") {
            ToolCall("timer.set", mapOf("seconds" to toSeconds(it.groupValues[4], it.groupValues[5]).toString()) +
                listOfNotNull(it.groupValues[7].takeIf(String::isNotBlank)?.let { l -> "label" to l }))
        },
        rule("""^(set (a |an )?)?(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?) timer$""") {
            ToolCall("timer.set", mapOf("seconds" to toSeconds(it.groupValues[3], it.groupValues[4]).toString()))
        },
        // "set an alarm for 7", "wake me at 6:30 a.m.", "alarm at 8:15", "7 o'clock pm", "noon", "midnight", and a day
        // word before or after the time ("wake me up tomorrow at 7", "7 tomorrow morning", "nine tonight").
        // Minutes past 59 are not a time, so "6:99" falls through like any other words.
        rule("""^(?:(?:set (?:an )?alarm|wake me(?: up)?)(?: (?:for )?$DAY)? (?:for |at )?|alarm(?: (?:for )?$DAY)? (?:for|at) )(?:(\d{1,2})(?::([0-5]\d)| o['’]? ?clock)?|(?:12 )?(noon|midday|midnight))\s*$AM_PM?(?:,? $DAY)?$""") {
            val word = it.groupValues[5].lowercase()
            val ampm = it.groupValues[6]
            val h = when {
                word.isEmpty() -> alarmHour(it.groupValues[3].toInt(), ampm, listOf(it.groupValues[1], it.groupValues[2], it.groupValues[7]))
                ampm.isNotBlank() -> null // "noon pm" isn't a time
                word == "midnight" -> 0
                else -> 12
            } ?: return@rule null
            ToolCall("alarm.set", mapOf("hour" to h.toString(), "minute" to (it.groupValues[4].ifBlank { "0" })))
        },
    )

    private val rules: List<Rule> = listOf(
        // Time and date
        rule("""^((what('?s| is) the )?time( is it)?|what time is it)( (now|here))?\??$""") { ToolCall("time.now") },
        rule("""^what time is it in (.+?)\??$""") { ToolCall("time.now", mapOf("place" to it.groupValues[1])) },
        rule("""^(what('?s| is) (the |today'?s )?date|what day is it)( today)?\??$""") { ToolCall("time.now") },
        rule("""^how many days (until|till|to) (.+?)\??$""") { ToolCall("time.days_until", mapOf("date" to it.groupValues[2])) },
        // Date arithmetic and counting: code, never the model
        rule("""^what(?:'s| is| was| will be)? ?(?:the )?(?:day|date)?(?: is| was| will it be)? (\d+) (days?|weeks?|months?|years?) (from|after|before|ago)\b ?(.*?)\??$""") {
            val sign = if (it.groupValues[3].lowercase() in setOf("before", "ago")) "-" else ""
            val date = it.groupValues[4].trim().ifEmpty { "today" }
            if (date in DateMath.NOW || Dates.parse(date, java.time.LocalDate.now()) != null) {
                ToolCall("time.date_math", mapOf("date" to date, "amount" to sign + it.groupValues[1], "unit" to it.groupValues[2]))
            } else {
                null
            }
        },
        rule("""^what day(?: of the week)? (?:is|was|will) (.+?)(?: be| fall on| on)?\??$""") {
            val date = it.groupValues[1].trim()
            if (Dates.parse(date, java.time.LocalDate.now()) != null) ToolCall("time.date_math", mapOf("date" to date)) else null
        },
        rule("""^how many (letters|characters|words) (?:are |are there )?in (?:the (?:word|phrase|sentence) )?(.+?)\??$""") {
            ToolCall("text.count", mapOf("text" to it.groupValues[2], "what" to it.groupValues[1]))
        },
        rule("""^how many (?:times does )?(?:(?:the )?letters? )?["']?([a-z])["']?(?:'?s)?(?: letters?)? (?:are |are there |is |is there |appears? |show up |shows up )?in (?:the word )?(.+?)\??$""") {
            ToolCall("text.count", mapOf("text" to it.groupValues[2], "what" to it.groupValues[1]))
        },
        // Timers and alarms
        *time.toTypedArray(),
        // The same in number words ("wake me up at six thirty", "timer for twenty five minutes"), which recognisers
        // often write: the time rules run again with the words as digits. Nothing else sees the digits.
        rule("""^.+$""") {
            val said = NumberWords.digits(it.value)
            if (said == it.value) null else time.firstNotNullOfOrNull { r -> r.pattern.matchEntire(said)?.let(r.build) }
        },
        rule("""^(show|list|lemme see|let me see) (my )?alarms$""") { ToolCall("alarm.show") },
        // Calculator
        rule("""^(what('?s| is) |calculate |compute )?([-+*/x×÷^().%\d\s]+|.*\b(plus|minus|times|divided by|percent of|squared|cubed|square root of)\b.*)\??$""") {
            val e = it.groupValues[3].trim()
            if (e.any(Char::isDigit) && e.any { c -> c in "+-*/x×÷^%" || c.isLetter() }) ToolCall("calc.eval", mapOf("expression" to e)) else null
        },
        rule("""^(convert |what'?s |what is )?(-?[\d.]+)\s*([a-z°]+)\s+(to|in|into)\s+([a-z°]+)\??$""") {
            ToolCall("calc.convert", mapOf("value" to it.groupValues[2], "from" to it.groupValues[3], "to" to it.groupValues[5]))
        },
        // The agent switch: a video goes to YouTube, music to the music app cfg uses (not Spotify). Above the app rules:
        // "open music and play kanye west" is music, not an app of that name.
        rule("""^.+$""") {
            if (!agent()) return@rule null
            app.geeg.agent.YouTubeAsk.query(it.value)?.let { q -> return@rule ToolCall("youtube.play", mapOf("query" to q)) }
            USE_FOR_MUSIC.matchEntire(it.value)?.let { m -> return@rule ToolCall("music.use", mapOf("player" to m.groupValues[1].trim())) }
            app.geeg.agent.MusicAsk.parse(it.value)?.let { ask ->
                ToolCall("music.play", listOfNotNull(ask.query?.let { q -> "query" to q }, ask.player?.let { p -> "player" to p }).toMap())
            }
        },
        // Apps (a file named in the request is opened as a file, not an app)
        rule("""^open (the |my )?(file|document) (called |named )?(.+)$""") { ToolCall("file.open", mapOf("name" to it.groupValues[4])) },
        // The agent switch: an app asked for in ordinary speech ("pull up YouTube", "let me see my photos", "music").
        rule("""^.+$""") {
            if (!agent()) return@rule null
            when (val wanted = app.geeg.agent.AppAsk.find(it.value, apps())) {
                is app.geeg.agent.Wanted.App -> ToolCall("app.open", mapOf("name" to wanted.name))
                is app.geeg.agent.Wanted.Kind -> ToolCall("app.open", mapOf("name" to wanted.kind.words.first()))
                null -> null
            }
        },
        // With the agent on, "open Chrome and search for cheap phones" is a task inside the app (a job), not an app of that name.
        rule("""^(open|launch|start) (the )?(.+?)( app)?$""") {
            val task = agent() && (AND_THEN.containsMatchIn(it.groupValues[3]) || app.geeg.agent.ScreenTask.parse(it.value, apps()) != null)
            if (task) null else ToolCall("app.open", mapOf("name" to it.groupValues[3]))
        },
        rule("""^(close|kill|force stop) (the )?(.+?)( app)?$""") { ToolCall("app.close", mapOf("name" to it.groupValues[3])) },
        // Device
        rule("""^(turn |switch )?(wi-?fi|bluetooth|flashlight|torch|do not disturb|dnd|airplane mode) (on|off)$""") {
            ToolCall("device.toggle", mapOf("setting" to setting(it.groupValues[2]), "state" to it.groupValues[3].lowercase()))
        },
        rule("""^(turn |switch )(on|off) (the )?(wi-?fi|bluetooth|flashlight|torch|do not disturb|dnd|airplane mode)$""") {
            ToolCall("device.toggle", mapOf("setting" to setting(it.groupValues[4]), "state" to it.groupValues[2].lowercase()))
        },
        rule("""^(set )?(the )?(brightness|volume) (to )?(\d{1,3})\s*(%|percent)?$""") {
            ToolCall("device.level", mapOf("setting" to it.groupValues[3].lowercase(), "percent" to it.groupValues[5]))
        },
        rule("""^(turn (the )?)?(brightness|volume) (up|down)$""") {
            ToolCall("device.level", mapOf("setting" to it.groupValues[3].lowercase(), "percent" to it.groupValues[4].lowercase()))
        },
        // "make the screen a bit dimmer", "dim the screen": the model once took these for screen reading.
        rule("""^(make|turn) (the |my )?(screen|display|phone) (a (little )?(bit )?|slightly )?(dimmer|darker|brighter|lighter)$""") {
            ToolCall("device.level", mapOf("setting" to "brightness", "percent" to if (it.groupValues[7].lowercase() in setOf("dimmer", "darker")) "down" else "up"))
        },
        rule("""^(dim|brighten)( up)? (the |my )?(screen|display)( a little bit| a little| a bit| slightly)?$""") {
            ToolCall("device.level", mapOf("setting" to "brightness", "percent" to if (it.groupValues[1].lowercase() == "dim") "down" else "up"))
        },
        rule("""^(lower|raise) (the )?(brightness|volume)( a little bit| a little| a bit| slightly)?$""") {
            ToolCall("device.level", mapOf("setting" to it.groupValues[3].lowercase(), "percent" to if (it.groupValues[1].lowercase() == "lower") "down" else "up"))
        },
        rule("""^(mute|unmute)( (the )?(phone|volume))?$""") {
            ToolCall("device.level", mapOf("setting" to "volume", "percent" to if (it.groupValues[1].lowercase() == "mute") "0" else "up"))
        },
        // Media keys
        rule("""^(pause|stop)( (the )?(music|song|audio|playback))?$""") { ToolCall("media.key", mapOf("key" to "pause")) },
        rule("""^(resume|continue|unpause)( (the )?(music|song|audio|playback))?$""") { ToolCall("media.key", mapOf("key" to "play")) },
        rule("""^(skip|next)( (the )?(song|track))?$|^next (song|track)$""") { ToolCall("media.key", mapOf("key" to "next")) },
        // A bare "go back" is the screen's Back key (further down), not the previous song.
        rule("""^(previous|last)( (song|track))?$|^go back (a |one )?(song|track)$""") { ToolCall("media.key", mapOf("key" to "previous")) },
        rule("""^what('?s| is) (this song|playing)\??$""") { ToolCall("media.now_playing") },
        // Clipboard
        rule("""^(read|what('?s| is) (on|in)) (my |the )?clipboard\??$""") { ToolCall("clipboard.read") },
        rule("""^copy (.+)$""") { ToolCall("clipboard.write", mapOf("text" to it.groupValues[1])) },
        // Phone status
        rule("""^(how much |what('?s| is) (my |the )?)?battery( left| level)?\??$""") { ToolCall("status.get", mapOf("what" to "battery")) },
        // Live on the N30 (Dec 16): "is my phone charging right now" got "I don't have access to your phone's charging status."
        rule("""^(?:can you |could you )?(?:check |tell me )?how much battery (?:do )?i (?:have|got)(?: left)?\??$""") { ToolCall("status.get", mapOf("what" to "battery")) },
        rule("""^(?:is|are) (?:my |the )?(?:phone|battery|it) (?:charging|plugged in)(?: right now| now)?\??$""") { ToolCall("status.get", mapOf("what" to "battery")) },
        rule("""^(how much |what('?s| is) (my |the )?)?(storage|space)( left| free)?\??$""") { ToolCall("status.get", mapOf("what" to "storage")) },
        rule("""^(am i |is the phone )?(online|connected)\??$""") { ToolCall("status.get", mapOf("what" to "network")) },
        // Wave 2: music, info, people, memory
        // "play a movie" / "play the show X" is the media server's job, not Spotify's (unless cfg says "on spotify").
        rule("""^play (.+?)( on spotify)?$""") {
            if (agent() || it.groupValues[2].isBlank() && VIDEO.containsMatchIn(it.groupValues[1])) null
            else ToolCall("spotify.play", mapOf("query" to it.groupValues[1]))
        },
        rule("""^(search( the web)?( for)?|look up|google) (.+)$""") { ToolCall("web.search", mapOf("query" to it.groupValues[4])) },
        rule("""^(what('?s| is) the )?weather( like)?( today| now)?( in (.+?))?\??$""") {
            ToolCall("weather.get", listOfNotNull(it.groupValues[6].takeIf(String::isNotBlank)?.let { p -> "place" to p }).toMap())
        },
        rule("""^(what('?s| is) the )?weather( like)? tomorrow( in (.+?))?\??$|^(will it rain|is it (?:going to|gonna) rain) (?:tomorrow|tmrw)( in (.+?))?\??$""") {
            val place = it.groupValues[5].ifBlank { it.groupValues[8] }
            ToolCall("weather.get", mapOf("when" to "tomorrow") + listOfNotNull(place.takeIf(String::isNotBlank)?.let { p -> "place" to p }))
        },
        rule("""^(what('?s| is) (on )?my (calendar|schedule)|what do i (?:have|got))( (today|tomorrow|on .+))?\??$""") {
            val d = it.groupValues[6].removePrefix("on ").trim()
            ToolCall("calendar.day", listOfNotNull(d.takeIf(String::isNotBlank)?.let { x -> "date" to x }).toMap())
        },
        rule("""^(call|ring|phone) (.+)$""") { ToolCall("phone.call", mapOf("who" to it.groupValues[2])) },
        rule("""^(text|message|msg|sms) (.+?) (saying|that|to say) (.+)$""") { ToolCall("phone.text", mapOf("who" to it.groupValues[2], "message" to it.groupValues[4])) },
        rule("""^(read( me)?|what are) (my )?(?:notifications|notifs)\??$""") { ToolCall("notifications.read") },
        rule("""^(clear|dismiss) (all )?(my )?notifications$""") { ToolCall("notifications.clear") },
        // "reply to Alex saying sounds good": the name picks the message, it is never part of the words sent.
        rule("""^reply to (.+?),? (?:saying|with|that) (.+)$""") {
            ToolCall("notifications.reply", mapOf("who" to it.groupValues[1].trim(), "message" to it.groupValues[2]))
        },
        rule("""^reply (saying |with )?(.+)$""") { ToolCall("notifications.reply", mapOf("message" to it.groupValues[2])) },
        rule("""^(remember|note) (that )?(.+)$""") { ToolCall("note.save", mapOf("text" to it.groupValues[3])) },
        // "write a note that X": without this, a word like "day" in X can send it to a date tool.
        rule("""^(?:(?:write|take|make|add|jot)(?: down)?(?: me)? a (?:quick |short )?note(?::\s*| that | saying | )|write down (?:that )?)(.+)$""") {
            ToolCall("note.save", mapOf("text" to it.groupValues[1]))
        },
        rule("""^what(?: did|'d) i (?:tell you|say|said) (?:about|bout) (.+?)\??$|^(find|show) (my )?notes?( about (.+))?$""") {
            val q = it.groupValues[1].ifBlank { it.groupValues[5] }
            ToolCall("note.find", listOfNotNull(q.takeIf(String::isNotBlank)?.let { x -> "query" to x }).toMap())
        },
        rule("""^forget (the note about |about )?(.+)$""") { ToolCall("note.forget", mapOf("query" to it.groupValues[2])) },
        // Wave 3: files, photos, screen, maps, Termux, translate
        rule("""^(find|where('?s| is)) (my |the )?(file |document )?(called |named )?(.+?)( file| document)?\??$""") {
            if (it.groupValues[4].isBlank() && it.groupValues[5].isBlank() && it.groupValues[7].isBlank()) null
            else ToolCall("file.find", mapOf("name" to it.groupValues[6]))
        },
        rule("""^(read|what does) (the text (in|on) )?(my |the )?(last |latest |newest )?(photo|picture|pic|screenshot)( say)?\??$""") {
            ToolCall("photo.read_text", mapOf("which" to if (it.groupValues[6].lowercase() == "screenshot") "screenshot" else "photo"))
        },
        rule("""^(read|what('?s| is) on) (my |the )?screen\??$""") { ToolCall("screen.read") },
        // Wave 4: screen control (one step at a time)
        rule("""^(what can i (tap|press|click)|what buttons are there|(read|list) the buttons)( on (the |my )?screen)?\??$""") { ToolCall("screen.buttons") },
        rule("""^(tap|press|click)( on)? (the )?(.+?)( button)?$""") {
            val label = it.groupValues[4].trim()
            if (label.equals("back", true)) ToolCall("screen.back") else ToolCall("screen.tap", mapOf("label" to label))
        },
        rule("""^type (.+?)( in(to)? (the )?(.+?)( box| field)?)?$""") {
            ToolCall("screen.type", listOfNotNull("text" to it.groupValues[1].trim('"', '\''), it.groupValues[5].takeIf(String::isNotBlank)?.let { f -> "field" to f }).toMap())
        },
        rule("""^(scroll|swipe) (down|up)$""") { ToolCall("screen.scroll", mapOf("direction" to it.groupValues[2].lowercase())) },
        rule("""^(go back|back)$""") { ToolCall("screen.back") },
        rule("""^(go (to (the )?)?home( screen)?|home screen)$""") { ToolCall("screen.home") },
        rule("""^(directions|navigate|take me|get me) (to )?(.+?)( by (car|foot|bike|transit|bus|train)| walking| on foot)?$""") {
            val m = when (it.groupValues[5].ifBlank { it.groupValues[4].trim() }.lowercase()) {
                "foot", "walking", "on foot" -> "walk"; "bike" -> "bike"; "transit", "bus", "train" -> "transit"; else -> "drive"
            }
            ToolCall("maps.directions", mapOf("to" to it.groupValues[3], "mode" to m))
        },
        rule("""^where am i\??$""") { ToolCall("maps.where_am_i") },
        rule("""^run (my |the )?(.+?) script( in termux)?$""") { ToolCall("termux.run", mapOf("script" to it.groupValues[2])) },
        rule("""^(how do (you|i) say|translate) (.+?) (in|into|to) ([a-z]+)\??$""") {
            ToolCall("translate", mapOf("text" to it.groupValues[3].trim('"', '\''), "language" to it.groupValues[5]))
        },
        // Pokémon GO events (phase 13)
        rule("""^(what('?s| is| are) (on |happening )?(in )?|any )?(pok[eé]mon go|pogo)( events?)?( (today|this week|on))?\??$""") { ToolCall("pogo.events") },
        rule("""^(?:(?:give|get) me |gimme |what'?s )?(?:my |the )?(?:morning |daily )?briefing$|^brief me$""") { ToolCall("routine.run", mapOf("name" to "good morning")) },
        // Routines
        rule("""^(good ?night|good ?morning|i'?m (leaving|home)|run (my )?(.+) routine)$""") {
            val name = it.groupValues[4].ifBlank { it.groupValues[1] }
            ToolCall("routine.run", mapOf("name" to name))
        },
    )

    fun match(request: String): ToolCall? = matches(request).firstOrNull()

    /** Every rule's call for this request, in table order; the runner takes the first its tools accept. */
    fun matches(request: String): List<ToolCall> {
        val text = clean(request)
        return rules.mapNotNull { r -> r.pattern.matchEntire(text)?.let(r.build) }
    }

    companion object {
        private val VIDEO = Regex("""^(?:a |an |the |some |my )?(?:random |next )?(?:movie|film|show|episode|tv show|series|video)\b|\bon (?:the )?(?:tv|apple tv|jellyfin)$""", RegexOption.IGNORE_CASE)
        // "geegee" before "geeg": the Geegee build is spoken to by that name (it used to leave "ee, what time is it").
        private val lead = Regex("""^(hey |ok |okay |yo )?((?:geegee|geeg)[,.!]?\s*)?(please |can you |could you |would you )*""", RegexOption.IGNORE_CASE)
        private val tail = Regex("""[\s,]*(geegee|geeg)?[\s,]*(please|pls|plz|for me|thanks|thank you|real quick|lol)?[\s,]*(geegee|geeg)?[\s.!]*$""", RegexOption.IGNORE_CASE)
        private val AND_THEN = Regex(""" and (?:then )?\w+""", RegexOption.IGNORE_CASE)
        private val USE_FOR_MUSIC = Regex("""^(?:use|set) (.+?) (?:for|as) (?:my |the )?music(?: app| player)?$""", RegexOption.IGNORE_CASE)

        private val politeTail = Regex("""[\s,]*(please|pls|plz|for me|thanks|thank you|real quick|lol)?[\s.!]*$""", RegexOption.IGNORE_CASE)
        private val spaces = Regex("""\s+""")

        /**
         * Drops "hey geeg", "please" and the like at either end. A trailing "geeg" goes only when
         * words are left besides the verb: "close geeg" and "open geeg" keep Geeg as the object.
         */
        fun clean(s: String): String {
            val led = s.trim().replace(lead, "")
            val full = led.replace(tail, "").replace(spaces, " ").trim()
            if (full.split(' ').size >= 2) return full
            return led.replace(politeTail, "").replace(spaces, " ").trim()
        }

        fun toSeconds(n: String, unit: String): Long {
            val v = n.toLong()
            return when (unit.lowercase().first()) {
                'h' -> v * 3600
                'm' -> v * 60
                else -> v
            }
        }

        /**
         * am or pm as written or heard: "am", "a.m.", "a.m" (clean() drops a last full stop), "a m". One group,
         * read by to24.
         */
        const val AM_PM = """([ap]\.? ?m\.?)"""

        /**
         * The day words an alarm may carry. The phone's alarm rings at the next time the clock shows that hour and
         * minute, so only "today/tonight/tomorrow" words are taken; "on Friday", "every day", "the day after
         * tomorrow" would ring on the wrong day and are left out on purpose. One group.
         */
        const val DAY = """(tomorrow(?: morning| afternoon| evening| night)?|(?:this|in the) (?:morning|afternoon|evening)|tonight|at night)"""

        /**
         * The 24-hour hour of an alarm with its day words: "morning" makes 1 to 11 am, "afternoon", "evening",
         * "night" and "tonight" make it pm; a plain "tomorrow" changes nothing. An am/pm that disagrees with them,
         * or two that disagree with each other, is no time.
         */
        fun alarmHour(h: Int, ampm: String, days: List<String>): Int? {
            val halves = days.filter(String::isNotBlank).mapNotNull { d ->
                val day = d.lowercase()
                when {
                    "morning" in day -> "am"
                    listOf("afternoon", "evening", "night").any { w -> w in day } -> "pm"
                    else -> null
                }
            }.distinct()
            val half = halves.singleOrNull() ?: return if (halves.isEmpty()) to24(h, ampm) else null
            val said = ampm.lowercase().replace(".", "").replace(" ", "")
            return when {
                said.isNotEmpty() -> if (said == half) to24(h, ampm) else null
                h in 1..11 -> to24(h, half)
                h >= 13 && half == "am" -> null
                else -> to24(h, "")
            }
        }

        fun to24(h: Int, ampm: String): Int? {
            val p = ampm.lowercase().replace(".", "").replace(" ", "")
            return when {
                p == "am" && h in 1..12 -> if (h == 12) 0 else h
                p == "pm" && h in 1..12 -> if (h == 12) 12 else h + 12
                p.isEmpty() && h in 0..23 -> h
                else -> null
            }
        }

        fun setting(s: String) = when (s.lowercase().replace("-", "")) {
            "wifi" -> "wifi"
            "bluetooth" -> "bluetooth"
            "flashlight", "torch" -> "flashlight"
            "do not disturb", "dnd" -> "dnd"
            else -> "airplane"
        }
    }
}
