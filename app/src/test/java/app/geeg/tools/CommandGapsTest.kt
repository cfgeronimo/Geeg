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
