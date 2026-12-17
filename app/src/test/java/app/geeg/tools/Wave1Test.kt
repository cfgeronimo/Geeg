package app.geeg.tools

import java.time.Clock
import java.time.Instant
import java.time.ZoneId
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Wave1Test {
    private val clock = Clock.fixed(Instant.parse("2026-12-15T17:30:00Z"), ZoneId.of("America/Los_Angeles"))
    private val alarms = FakeAlarms()
    private val apps = FakeApps(
        listOf(
            InstalledApp("Spotify", "com.spotify.music"), InstalledApp("Google Maps", "com.google.android.apps.maps"),
            InstalledApp("RegiBot", "com.cfg.regibot"), InstalledApp("Pokémon GO", "com.nianticlabs.pokemongo"),
            InstalledApp("Geeg", "app.geeg"),
        ),
    )
    private val device = FakeDevice()
    private val media = FakeMedia()
    private val clipboard = FakeClipboard()
    private val routines = Routines()
    private val registry = ToolRegistry(Wave1.tools(clock, alarms, apps, device, media, clipboard, FakeStatus(), routines))
    private var modelReply: String? = null
    private var lastPrompt = ""
    private var lastGrammar = ""
    private val runner = ToolRunner(registry, ToolRules()) { p, g -> lastPrompt = p; lastGrammar = g; modelReply }
        .also { routines.runner = it }

    private fun say(s: String) = runBlocking { runner.handle(s) }
    private fun spoken(s: String) = (say(s) as ToolRunner.Outcome.Ran).result.spoken

    @Test fun timeAndDate() {
        assertEquals("It's 9:30 AM, Tuesday, December 15.", spoken("what time is it"))
        assertEquals("It's 5:30 PM in London, Tuesday, December 15.", spoken("Hey Geeg, what time is it in London?"))
        assertEquals("10 days, on Friday, December 25.", spoken("how many days until christmas"))
        assertEquals("That's tomorrow.", spoken("how many days until December 16th"))
    }

    @Test fun calculatorIsExact() {
        assertEquals("That's 7.", spoken("what's 5 plus 2"))
        assertEquals("That's 16.", spoken("20 percent of 80"))
        assertEquals("That's 0.3.", spoken("0.1 + 0.2"))
        assertEquals("That's 4.", spoken("square root of 16"))
        assertEquals("That's 14.", spoken("2 + 3 * 4"))
        assertEquals(null, Calculator.eval("2 +"))
    }

    @Test fun unitConversion() {
        assertEquals("10 miles is 16.09 km.", spoken("convert 10 miles to km"))
        assertEquals("212 f is 100 c.", spoken("212 f to c"))
        assertNull(Calculator.convert(1.0, "kg", "miles"))
    }

    @Test fun timersAndAlarms() {
        assertEquals("Timer set for 5 minutes.", spoken("set a timer for 5 minutes"))
        assertEquals("Timer set for 1 hour.", spoken("1 hour timer"))
        assertEquals(listOf(300L to null, 3600L to null), alarms.timers)
        assertEquals("Alarm set for 7:15 AM.", spoken("wake me up at 7:15 am"))
        assertEquals("Alarm set for 6:00 PM.", spoken("set alarm for 6 pm"))
        assertEquals(listOf(Triple(7, 15, null), Triple(18, 0, null)), alarms.alarms)
    }

    @Test fun openAppsByFuzzyName() {
        assertEquals("Opening Spotify.", spoken("open spotify"))
        assertEquals("Opening RegiBot.", spoken("open regibot"))
        assertEquals("Opening Google Maps.", spoken("launch maps"))
        assertEquals("Opening Pokémon GO.", spoken("open pokemon go"))
        assertEquals("Opening Spotify.", spoken("open spotfy"))
        assertFalse((say("open zzzzzz") as ToolRunner.Outcome.Ran).result.ok)
    }

    @Test fun closingAnAppIsTierBAndNeverCloseGeeg() {
        assertEquals("Closed Spotify.", spoken("close spotify"))
        assertEquals("I can't close myself.", spoken("close geeg"))
    }

    @Test fun deviceToggleAndLevels() {
        assertEquals("Flashlight on.", spoken("turn on the flashlight"))
        assertEquals("Wi-Fi off. Say \"turn Wi-Fi on\" to undo.", spoken("wifi off"))
        assertEquals("Brightness at 40 percent.", spoken("set brightness to 40%"))
        assertEquals("Volume at 60 percent.", spoken("turn volume up"))
        assertEquals("Volume at 0 percent.", spoken("mute"))
        assertEquals("Brightness at 30 percent.", spoken("could you make the screen a bit dimmer"))
        assertEquals("Brightness at 40 percent.", spoken("brighten the screen"))
        assertEquals("Brightness at 30 percent.", spoken("dim the screen a little"))
        assertEquals("Volume at 0 percent.", spoken("lower the volume slightly"))
        assertEquals(listOf("flashlight" to true, "wifi" to false), device.toggles)
    }

    @Test fun mediaClipboardStatus() {
        assertEquals("Paused.", spoken("pause the music"))
        assertEquals("Skipped.", spoken("next song"))
        assertEquals("That's Snooze — SZA.", spoken("what's playing"))
        assertEquals("Copied.", spoken("copy the door code is 4421"))
        assertEquals("It says: the door code is 4421", spoken("what's on my clipboard"))
        assertEquals("Battery is at 64 percent and charging.", spoken("battery"))
        assertEquals("41.0 GB free of 128.0 GB.", spoken("how much storage left"))
    }

    @Test fun routinesRunEachStep() {
        assertEquals("Do Not Disturb on. Brightness at 10 percent.", spoken("goodnight"))
    }

    @Test fun unknownRequestsGoToTheModelWithOnlyOneGroup() {
        modelReply = """{"tool": "timer.set", "args": {"seconds": "900", "label": "pasta"}}"""
        assertEquals("Timer set for 15 minutes.", spoken("can you remind me in a quarter hour about the pasta timer"))
        assertTrue(lastPrompt.contains("timer.set"))
        assertFalse(lastPrompt.contains("app.open"))
        assertTrue(lastGrammar.contains("\"\\\"timer.set\\\"\""))
    }

    @Test fun badModelRepliesAreNotRun() {
        modelReply = """{"tool": "timer.set", "args": {"seconds": "lots"}}"""
        assertEquals(ToolRunner.Outcome.NotATool, say("remind me about the pasta timer later"))
        modelReply = """{"tool": "rm -rf"}"""
        assertEquals(ToolRunner.Outcome.NotATool, say("remind me about the timer"))
        modelReply = """{"tool": "none"}"""
        assertEquals(ToolRunner.Outcome.NotATool, say("set a timer thingy"))
    }

    @Test fun chatIsNotATool() {
        assertEquals(ToolRunner.Outcome.NotATool, say("tell me a joke about cats"))
    }
}

class ConfirmTest {
    private class Dangerous : Tool {
        var ran = 0
        override val name = "phone.call"
        override val group = ToolGroup.PEOPLE
        override val description = "Calls someone."
        override val params = listOf(Param("who", Param.Type.TEXT, "who"))
        override fun tier(args: Map<String, String>) = Tier.C
        override suspend fun run(args: Map<String, String>): ToolResult { ran++; return ToolResult.done("Calling ${args["who"]}.") }
    }

    @Test fun tierCWaitsForAClearYes() = runBlocking {
        val tool = Dangerous()
        val runner = ToolRunner(ToolRegistry(listOf(tool)), ToolRules()) { _, _ -> """{"tool":"phone.call","args":{"who":"Mom"}}""" }
        val ask = runner.handle("call mom")
        assertTrue(ask is ToolRunner.Outcome.NeedsYes)
        assertTrue(runner.waitingForYes)
        assertTrue(runner.handle("what?") is ToolRunner.Outcome.Cancelled)
        assertEquals(0, tool.ran)
        runner.handle("call mom")
        val ran = runner.handle("yes")
        assertEquals("Calling mom.", (ran as ToolRunner.Outcome.Ran).result.spoken)
        assertEquals(1, tool.ran)
    }
}

class ThinkingPolicyTest {
    @Test fun offForToolsAndChatOnForHarderQuestionsAndResearch() {
        assertFalse(ThinkingPolicy.decide("set a timer", isToolOrCommand = true).on)
        assertFalse(ThinkingPolicy.decide("hey what's up", false).on)
        assertTrue(ThinkingPolicy.decide("why does the moon cause tides on earth", false).on)
        assertEquals(ThinkingPolicy.RESEARCH_BUDGET, ThinkingPolicy.decide("research the best e-bikes", false).budget)
        assertEquals(ThinkingPolicy.THINK_HARD_BUDGET, ThinkingPolicy.decide("think hard about this", false).budget)
        assertFalse(ThinkingPolicy.decide("why does the moon cause tides on earth", false, inCall = true).on)
    }
}
