package app.geeg.tools

import app.geeg.laptop.LaptopCommands
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Phrases from the 0.5 commands batch that the rule table missed (APP_GAPS_commands.md). */
class CommandGapsTest {
    private val rules = ToolRules()

    private fun tool(say: String) = rules.match(say)?.tool

    @Test
    fun casualPhrasingStillHitsTheRule() {
        assertEquals("note.find", tool("what'd i say bout the beach day"))
        assertEquals("the beach day", rules.match("what'd i say bout the beach day")?.args?.get("query"))
        assertEquals("routine.run", tool("gimme my daily briefing"))
        assertEquals("routine.run", tool("morning briefing"))
        assertEquals("routine.run", tool("brief me"))
        assertEquals("translate", tool("translate good morning to japanese pls"))
        assertEquals("media.key", tool("yo pause the song real quick"))
        assertEquals("routine.run", tool("good night, Geeg"))
        assertEquals("phone.text", tool("msg testy that dinner's at seven"))
        assertEquals("notifications.read", tool("read me my notifs"))
        assertEquals("alarm.show", tool("lemme see my alarms"))
        assertEquals("calendar.day", tool("what do i got tomorrow"))
        assertEquals("weather.get", tool("is it gonna rain tmrw in seattle"))
        assertEquals("calc.convert", tool("whats 70 f in c"))
        assertEquals("photo.read_text", tool("what does my latest pic say"))
    }

    @Test
    fun theFilmServerIsKnownBySpokenSpellings() {
        assertTrue(LaptopCommands.isMedia("is jelly fin running"))
        assertTrue(LaptopCommands.isMedia("what was i watchin last night"))
    }

    @Test
    fun groupKeywordsCoverTheMissedWords() {
        assertTrue(ToolGroup.SCREEN.keywords.containsMatchIn("type hello"))
        assertTrue(ToolGroup.PHONE.keywords.containsMatchIn("make the screen a bit dimmer"))
        assertTrue(ToolGroup.PHONE.keywords.containsMatchIn("gimme my daily briefing"))
        assertTrue(ToolGroup.TIME_MATH.keywords.containsMatchIn("wake me up at six thirty"))
    }
}

/** The audit's last gap: times and lengths said in number words reach the alarm and timer rules like their digits. */
class SpokenNumberTimesTest {
    private val rules = ToolRules()

    private fun alarm(h: Int, m: String) = ToolCall("alarm.set", mapOf("hour" to "$h", "minute" to m))
    private fun timer(s: Long) = ToolCall("timer.set", mapOf("seconds" to "$s"))

    @Test
    fun alarmTimesInWordsSetTheSameAlarmAsDigits() {
        val cases = listOf(
            Triple("wake me up at six thirty", "wake me up at 6:30", alarm(6, "30")),
            Triple("set an alarm for seven", "set an alarm for 7", alarm(7, "0")),
            Triple("set an alarm for seven thirty am", "set an alarm for 7:30 am", alarm(7, "30")),
            Triple("set an alarm for quarter past eight", "set an alarm for 8:15", alarm(8, "15")),
            Triple("wake me at a quarter past eight", "wake me at 8:15", alarm(8, "15")),
            Triple("set an alarm for half past six", "set an alarm for 6:30", alarm(6, "30")),
            Triple("set an alarm for quarter to nine", "set an alarm for 8:45", alarm(8, "45")),
            Triple("wake me at quarter to one am", "wake me at 12:45 am", alarm(0, "45")),
            Triple("wake me at six forty five", "wake me at 6:45", alarm(6, "45")),
            Triple("wake me at six forty-five", "wake me at 6:45", alarm(6, "45")),
            Triple("set an alarm for ten fifteen pm", "set an alarm for 10:15 pm", alarm(22, "15")),
            Triple("wake me up at six oh five", "wake me up at 6:05", alarm(6, "05")),
            Triple("hey geeg wake me up at six thirty please", "wake me up at 6:30", alarm(6, "30")),
        )
        for ((words, digits, call) in cases) {
            assertEquals(digits, call, rules.match(digits))
            assertEquals(words, call, rules.match(words))
        }
    }

    @Test
    fun timerLengthsInWordsSetTheSameTimerAsDigits() {
        val cases = listOf(
            Triple("set a timer for twenty five minutes", "set a timer for 25 minutes", timer(1500)),
            Triple("set a timer for an hour", "set a timer for 1 hour", timer(3600)),
            Triple("timer for ninety seconds", "timer for 90 seconds", timer(90)),
            Triple("five minute timer", "5 minute timer", timer(300)),
        )
        for ((words, digits, call) in cases) {
            assertEquals(digits, call, rules.match(digits))
            assertEquals(words, call, rules.match(words))
        }
    }

    @Test
    fun halvesAndQuartersOfALengthSetTheTimerInWholeSeconds() {
        val cases = listOf(
            Triple("set a timer for half an hour", "set a timer for 30 minutes", timer(1800)),
            Triple("set a timer for an hour and a half", "set a timer for 90 minutes", timer(5400)),
            Triple("set a timer for a minute and a half", "set a timer for 90 seconds", timer(90)),
            Triple("set a timer for a quarter of an hour", "set a timer for 15 minutes", timer(900)),
            Triple("set a timer for two and a half minutes", "set a timer for 150 seconds", timer(150)),
            Triple("set a timer for 2 and a half minutes", "set a timer for 150 seconds", timer(150)),
            Triple("set a timer for one and a half hours", "set a timer for 90 minutes", timer(5400)),
        )
        for ((words, digits, call) in cases) {
            assertEquals(digits, call, rules.match(digits))
            assertEquals(words, call, rules.match(words))
        }
    }

    @Test
    fun amAndPmWithDotsOrSpacesReadLikeAmAndPm() {
        val cases = listOf(
            Triple("set an alarm for 7 a.m.", "set an alarm for 7 am", alarm(7, "0")),
            Triple("wake me at 6:30 p.m.", "wake me at 6:30 pm", alarm(18, "30")),
            Triple("set an alarm for seven thirty a.m.", "set an alarm for 7:30 am", alarm(7, "30")),
            Triple("set an alarm for 7 a m", "set an alarm for 7 am", alarm(7, "0")),
            Triple("set an alarm for 7 p m", "set an alarm for 7 pm", alarm(19, "0")),
            Triple("set an alarm for 7 P.M", "set an alarm for 7 pm", alarm(19, "0")),
        )
        for ((said, plain, call) in cases) {
            assertEquals(plain, call, rules.match(plain))
            assertEquals(said, call, rules.match(said))
        }
    }

    @Test
    fun oClockNoonAndMidnightAreTheHourTheyName() {
        val cases = listOf(
            Triple("wake me up at seven o'clock", "wake me up at 7", alarm(7, "0")),
            Triple("set an alarm for 7 o'clock pm", "set an alarm for 7 pm", alarm(19, "0")),
            Triple("alarm for six o clock", "set an alarm for 6", alarm(6, "0")),
            Triple("set an alarm for 6 oclock", "set an alarm for 6", alarm(6, "0")),
            Triple("set an alarm for noon", "set an alarm for 12 pm", alarm(12, "0")),
            Triple("set an alarm for midday", "set an alarm for 12 pm", alarm(12, "0")),
            Triple("set an alarm for 12 noon", "set an alarm for 12 pm", alarm(12, "0")),
            Triple("wake me at midnight", "wake me at 12 am", alarm(0, "0")),
        )
        for ((said, plain, call) in cases) {
            assertEquals(plain, call, rules.match(plain))
            assertEquals(said, call, rules.match(said))
        }
    }

    @Test
    fun aBareAlarmAtOrForATimeSetsTheAlarm() {
        val cases = listOf(
            Triple("alarm at 8:15", "set an alarm for 8:15", alarm(8, "15")),
            Triple("alarm for 7", "set an alarm for 7", alarm(7, "0")),
            Triple("alarm at quarter past eight", "set an alarm for 8:15", alarm(8, "15")),
            Triple("alarm at half past six", "set an alarm for 6:30", alarm(6, "30")),
            Triple("alarm at quarter to nine", "set an alarm for 8:45", alarm(8, "45")),
        )
        for ((said, plain, call) in cases) {
            assertEquals(plain, call, rules.match(plain))
            assertEquals(said, call, rules.match(said))
        }
        // "tomorrow" agrees with the phone's next-time alarm, in either spelling.
        assertEquals(alarm(6, "30"), rules.match("set an alarm for 6:30 tomorrow"))
        assertEquals(alarm(6, "30"), rules.match("alarm for six thirty tomorrow"))
    }

    /** The phone's alarm rings at the next time the clock shows the hour, so today/tonight/tomorrow words agree with it. */
    @Test
    fun tomorrowTonightAndPartsOfTheDaySetTheAlarmTheyMean() {
        val cases = listOf(
            Triple("wake me up at seven tomorrow morning", "wake me up at 7 am", alarm(7, "0")),
            Triple("set an alarm for 6:30 in the morning", "set an alarm for 6:30 am", alarm(6, "30")),
            Triple("set an alarm for 6:30 this morning", "set an alarm for 6:30 am", alarm(6, "30")),
            Triple("wake me up tomorrow at six thirty", "wake me up at 6:30", alarm(6, "30")),
            Triple("wake me up tomorrow morning at seven", "wake me up at 7 am", alarm(7, "0")),
            Triple("set an alarm for tomorrow at 7", "set an alarm for 7", alarm(7, "0")),
            Triple("alarm for 7 tomorrow", "set an alarm for 7", alarm(7, "0")),
            Triple("alarm for 19 tomorrow", "set an alarm for 19", alarm(19, "0")),
            Triple("set an alarm for 7 pm tomorrow", "set an alarm for 7 pm", alarm(19, "0")),
            Triple("set an alarm for nine tonight", "set an alarm for 9 pm", alarm(21, "0")),
            Triple("wake me at 11 at night", "wake me at 11 pm", alarm(23, "0")),
            Triple("set an alarm for 8 this evening", "set an alarm for 8 pm", alarm(20, "0")),
            Triple("set an alarm for 8 in the evening", "set an alarm for 8 pm", alarm(20, "0")),
            Triple("set an alarm for 10 tomorrow night", "set an alarm for 10 pm", alarm(22, "0")),
            Triple("set an alarm for 6 tomorrow evening", "set an alarm for 6 pm", alarm(18, "0")),
            Triple("set an alarm for midnight tonight", "set an alarm for 12 am", alarm(0, "0")),
            Triple("alarm for three in the afternoon", "set an alarm for 3 pm", alarm(15, "0")),
            Triple("set an alarm for 2:15 this afternoon", "set an alarm for 2:15 pm", alarm(14, "15")),
            Triple("set an alarm for 4 tomorrow afternoon", "set an alarm for 4 pm", alarm(16, "0")),
            Triple("wake me up at seven o'clock tomorrow morning", "wake me up at 7 am", alarm(7, "0")),
            Triple("alarm at quarter past eight tomorrow", "set an alarm for 8:15", alarm(8, "15")),
            Triple("wake me at 6:30 a.m. tomorrow", "wake me at 6:30 am", alarm(6, "30")),
            Triple("set an alarm for 7 am in the morning", "set an alarm for 7 am", alarm(7, "0")),
            Triple("set an alarm for noon tomorrow", "set an alarm for 12 pm", alarm(12, "0")),
            Triple("wake me up tomorrow at 7 in the morning", "wake me up at 7 am", alarm(7, "0")),
        )
        for ((said, plain, call) in cases) {
            assertEquals(plain, call, rules.match(plain))
            assertEquals(said, call, rules.match(said))
        }
    }

    @Test
    fun aDayTheAlarmCannotKeepOrAHalfThatDisagreesSetsNothing() {
        for (p in listOf(
            "set an alarm for 7 on Friday", "wake me up on friday at 7", "set an alarm for 7 next week", "set an alarm for 7 on the 3rd",
            "set an alarm for 7 every day", "set an alarm for 7 on weekdays", "wake me up at 7 in two days",
            "wake me up at seven the day after tomorrow", "set an alarm for 7 pm in the morning", "set an alarm for 7 am tonight",
            "wake me up tomorrow morning at 7 tonight", "set an alarm for 19 in the morning",
            "I have an alarm tomorrow morning", "tomorrow morning I woke up at seven",
        )) {
            assertEquals(p, emptyList<ToolCall>(), rules.matches(p).filter { it.tool == "alarm.set" || it.tool == "timer.set" })
        }
    }

    @Test
    fun alarmListsAndQuestionsAboutAlarmsDoNotSetOne() {
        assertEquals(ToolCall("alarm.show"), rules.match("show my alarms"))
        for (p in listOf("show my alarms", "what alarms do I have", "is my alarm set", "what time is my alarm")) {
            assertEquals(p, emptyList<ToolCall>(), rules.matches(p).filter { it.tool == "alarm.set" || it.tool == "timer.set" })
        }
        assertEquals(null, rules.match("what alarms do I have"))
        assertEquals(null, rules.match("is my alarm set"))
        assertEquals(null, rules.match("what time is my alarm"))
    }

    @Test
    fun minutesPastFiftyNineAreNotATime() {
        assertEquals(null, rules.match("set an alarm for 6:99"))
        assertEquals(null, rules.match("wake me at 6:60"))
        assertEquals(alarm(6, "59"), rules.match("wake me at 6:59"))
    }

    @Test
    fun ordinarySentencesWithNumberWordsGoWhereTheyWent() {
        for (p in listOf(
            "play one more song", "call the three of them", "note: twenty people came", "set an alarm for twenty five minutes",
            "half past caring is where I am", "I got up at noon today", "the meeting is at seven o'clock",
        )) {
            assertEquals(p, emptyList<ToolCall>(), rules.matches(p).filter { it.tool == "alarm.set" || it.tool == "timer.set" })
        }
        assertEquals(ToolCall("spotify.play", mapOf("query" to "one more song")), rules.match("play one more song"))
        assertEquals(ToolCall("phone.call", mapOf("who" to "the three of them")), rules.match("call the three of them"))
    }

    @Test
    fun digitAlarmsAndTimersAreUnchanged() {
        assertEquals(alarm(18, "0"), rules.match("set alarm for 6 pm"))
        assertEquals(alarm(7, "15"), rules.match("wake me up at 7:15 am"))
        assertEquals(alarm(0, "0"), rules.match("set an alarm for 12 am"))
        assertEquals(alarm(19, "0"), rules.match("set an alarm for 19"))
        assertEquals(null, rules.match("set an alarm for 13 pm"))
        assertEquals(ToolCall("timer.set", mapOf("seconds" to "600", "label" to "pasta")), rules.match("set a timer for 10 minutes called pasta"))
        assertEquals(timer(3600), rules.match("1 hour timer"))
    }
}

class WhenFactTest {
    @Test
    fun whenQuestionsAboutSavedFactsSkipTheToolPick() {
        assertTrue(ToolRunner.notATool("when is the test bin day?"))
        assertTrue(ToolRunner.notATool("when's my sister's birthday"))
        assertEquals(false, ToolRunner.notATool("when is my next meeting"))
        assertEquals(false, ToolRunner.notATool("when does my alarm go off"))
        assertEquals(false, ToolRunner.notATool("when is sunset"))
    }
}
