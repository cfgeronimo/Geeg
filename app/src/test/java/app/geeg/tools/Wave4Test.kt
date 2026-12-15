package app.geeg.tools

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Wave4Test {
    private var labels: List<String>? = listOf("Compose", "Inbox", "Send", "Search mail", "Delete all", "Settings")
    private val tapped = ArrayList<String>()
    private val typed = ArrayList<Pair<String, String?>>()
    private val actions = ArrayList<String>()
    private val screen = object : ScreenControl {
        override fun buttons() = labels
        override fun tap(label: String): Boolean { tapped += label; return true }
        override fun type(text: String, field: String?): Boolean { typed += text to field; return true }
        override fun scroll(down: Boolean): Boolean { actions += if (down) "down" else "up"; return true }
        override fun back(): Boolean { actions += "back"; return labels != null }
        override fun home(): Boolean { actions += "home"; return labels != null }
    }
    private val runner = ToolRunner(ToolRegistry(Wave4.tools(screen)), ToolRules()) { _, _ -> null }
    private fun say(s: String) = runBlocking { runner.handle(s) }
    private fun spoken(s: String) = (say(s) as ToolRunner.Outcome.Ran).result.spoken

    @Test fun matchFindsTheButtonCfgMeant() {
        val l = listOf("Compose", "Search mail", "Settings", "Open settings menu")
        assertEquals("Compose", ScreenMatch.best(l, "compose"))
        assertEquals("Settings", ScreenMatch.best(l, "settings"))
        assertEquals("Search mail", ScreenMatch.best(l, "search"))
        assertEquals("Search mail", ScreenMatch.best(l, "the search mail"))
        assertNull(ScreenMatch.best(l, "checkout"))
        assertNull(ScreenMatch.best(l, ""))
    }

    @Test fun riskyWordsNeedAYes() {
        assertTrue(ScreenMatch.risky("Send"))
        assertTrue(ScreenMatch.risky("Delete all"))
        assertTrue(ScreenMatch.risky("Pay now"))
        assertTrue(ScreenMatch.risky("Log out"))
        assertFalse(ScreenMatch.risky("Compose"))
        assertFalse(ScreenMatch.risky("Inbox info"))
    }

    @Test fun safeTapRunsAndSaysHowToUndo() {
        assertEquals("Tapped Compose. Say \"go back\" to undo.", spoken("tap compose"))
        assertEquals(listOf("Compose"), tapped)
        assertEquals("Tapped Search mail. Say \"go back\" to undo.", spoken("press the search button"))
    }

    @Test fun riskyTapWaitsForAClearYes() {
        val o = say("tap send")
        assertTrue(o is ToolRunner.Outcome.NeedsYes)
        assertTrue(tapped.isEmpty())
        assertTrue(say("yes") is ToolRunner.Outcome.Ran)
        assertEquals(listOf("Send"), tapped)
        assertTrue(say("click delete all") is ToolRunner.Outcome.NeedsYes)
        assertTrue(say("no") is ToolRunner.Outcome.Cancelled)
        assertEquals(listOf("Send"), tapped)
    }

    @Test fun missingButtonIsSaidPlainly() {
        assertEquals("I can't see \"checkout\" on the screen.", spoken("tap checkout"))
    }

    @Test fun typeScrollBackHome() {
        spoken("type hello there into the search box")
        assertEquals("hello there" to "search", typed.last())
        assertEquals("Scrolled down.", spoken("scroll down"))
        assertEquals("Scrolled up.", spoken("swipe up"))
        assertEquals("Went back.", spoken("go back"))
        assertEquals("Home screen.", spoken("go home"))
        assertEquals(listOf("down", "up", "back", "home"), actions)
        assertTrue(spoken("what can i tap").startsWith("You can tap: Compose, Inbox"))
    }

    @Test fun offSaysHowItTurnsOn() {
        labels = null
        assertEquals(Wave4.OFF, spoken("tap compose"))
        assertEquals(Wave4.OFF, spoken("scroll down"))
    }

    @Test fun screenRulesDoNotStealOtherWaves() {
        val rules = ToolRules()
        for (p in listOf("open spotify", "pause", "next song", "what's on my screen", "call mom")) {
            assertFalse(p, rules.matches(p).firstOrNull()?.tool.orEmpty().let { it.startsWith("screen.") && it != "screen.read" })
        }
    }
}
