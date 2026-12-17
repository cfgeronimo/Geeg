package app.geeg.tools

import org.junit.Assert.assertEquals
import org.junit.Test

/** With all three waves loaded, each everyday phrase reaches the right tool through the rule table alone. */
class RoutingTableTest {
    private val rules = ToolRules()
    private val names = setOf(
        "time.now", "time.days_until", "calc.eval", "calc.convert", "timer.set", "alarm.set", "alarm.show", "app.open", "app.close",
        "device.toggle", "device.level", "media.key", "media.now_playing", "clipboard.read", "clipboard.write", "status.get", "routine.run",
        "spotify.play", "web.search", "weather.get", "calendar.day", "calendar.add", "phone.call", "phone.text", "notifications.read",
        "notifications.reply", "notifications.clear", "note.save", "note.find", "note.forget",
        "file.find", "file.open", "photo.read_text", "screen.read", "maps.directions", "maps.where_am_i", "termux.run", "translate",
    )

    private fun tool(s: String) = rules.matches(s).firstOrNull { it.tool in names }?.tool

    @Test fun everydayPhrases() {
        val cases = mapOf(
            "what time is it" to "time.now",
            "what's 12 times 7" to "calc.eval",
            "convert 5 kg to lbs" to "calc.convert",
            "set a timer for 10 minutes" to "timer.set",
            "wake me up at 6:30 am" to "alarm.set",
            "open spotify" to "app.open",
            "open the file lease" to "file.open",
            "close chrome" to "app.close",
            "turn wifi off" to "device.toggle",
            "brightness 30" to "device.level",
            "set brightness to 20 percent" to "device.level",
            "pause" to "media.key",
            "next song" to "media.key",
            "play hey jude" to "spotify.play",
            "copy hello" to "clipboard.write",
            "battery" to "status.get",
            "is my phone charging right now" to "status.get",
            "is the phone plugged in" to "status.get",
            "can you check how much battery i have left" to "status.get",
            "goodnight" to "routine.run",
            "search for best tacos near me" to "web.search",
            "what's the weather in Austin" to "weather.get",
            "will it rain tomorrow" to "weather.get",
            "what's on my calendar tomorrow" to "calendar.day",
            "call mom" to "phone.call",
            "text sam saying running late" to "phone.text",
            "read my notifications" to "notifications.read",
            "remember the wifi password is hunter2" to "note.save",
            "what did i tell you about the wifi" to "note.find",
            "find the file called invoice" to "file.find",
            "read my last screenshot" to "photo.read_text",
            "what's on my screen" to "screen.read",
            "take me to the airport" to "maps.directions",
            "where am i" to "maps.where_am_i",
            "run my backup script" to "termux.run",
            "translate good morning into french" to "translate",
        )
        for ((phrase, expected) in cases) assertEquals(phrase, expected, tool(phrase))
    }

    /** On the N30 (Dec 16) "write a note that the beach day is Saturday" ran a date tool ("day"). */
    @Test fun writingANoteSavesTheNote() {
        val cases = mapOf(
            "write a note that the beach day is Saturday" to "the beach day is Saturday",
            "take a note: buy sunscreen" to "buy sunscreen",
            "make a note saying call the plumber" to "call the plumber",
            "write down that the code is 4412" to "the code is 4412",
            "add a note about the gate code" to "about the gate code",
        )
        for ((phrase, text) in cases) {
            val call = rules.matches(phrase).firstOrNull { it.tool in names }
            assertEquals(phrase, "note.save", call?.tool)
            assertEquals(phrase, text, call?.args?.get("text"))
        }
        // Writing something else is still the chat model's job.
        assertEquals(null, tool("write a short plan for a beach day"))
    }

    @Test fun chatStaysChat() {
        for (p in listOf("tell me a story", "why is the sky blue", "who won the world cup in 2010", "hey how are you")) {
            assertEquals(p, null, tool(p))
        }
    }
}
