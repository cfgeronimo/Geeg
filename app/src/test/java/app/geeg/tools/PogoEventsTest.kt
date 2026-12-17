package app.geeg.tools

import java.time.Clock
import java.time.Instant
import java.time.ZoneId
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Phase 13: Pokémon GO events with the best local time and Pacific time. */
class PogoEventsTest {
    private val pacific = ZoneId.of("America/Los_Angeles")
    private val clock = Clock.fixed(Instant.parse("2026-12-15T17:30:00Z"), pacific) // Tue 9:30 AM Pacific

    // Taken from the live feed of 2026-12-15, trimmed.
    private val feed = """[
      {"eventID":"cd","name":"December Community Day 2026","eventType":"community-day","start":null,"end":null},
      {"eventID":"ended","name":"Max Monday","eventType":"max-mondays","start":"2026-12-14T06:00:00.000","end":"2026-12-14T21:00:00.000"},
      {"eventID":"gbl","name":"Great League","eventType":"go-battle-league","start":"2026-12-08T21:00:00.000Z","end":"2026-12-15T21:00:00.000Z"},
      {"eventID":"raids","name":"Mega Gengar in Mega Raids","eventType":"raid-battles","start":"2026-12-09T06:00:00.000","end":"2026-12-15T22:00:00.000"},
      {"eventID":"rh","name":"Ho-Oh Raid Hour","eventType":"raid-hour","start":"2026-12-16T18:00:00.000","end":"2026-12-16T19:00:00.000"},
      {"eventID":"far","name":"Clone Special Raid Day","eventType":"raid-day","start":"2026-12-19T00:00:00.000","end":"2026-12-19T23:59:00.000"}
    ]"""

    @Test
    fun keepsWhatIsOnOrStartingSoonWithTimedEventsFirst() {
        val names = PogoEvents.upcoming(feed, clock).map { it.name }
        assertEquals(listOf("Ho-Oh Raid Hour", "Mega Gengar in Mega Raids", "Great League"), names)
    }

    @Test
    fun localEventsGiveTheirLocalWindowAndPacificGlobalOnesConvert() {
        val items = PogoEvents.upcoming(feed, clock).associateBy { it.name }
        assertEquals(
            "Ho-Oh Raid Hour, tomorrow 6 PM to 7 PM local time, which is 6 PM to 7 PM Pacific",
            PogoEvents.sentence(items.getValue("Ho-Oh Raid Hour"), clock),
        )
        assertEquals("Great League, on now until today 1 PM Pacific", PogoEvents.sentence(items.getValue("Great League"), clock))
        assertEquals(
            "Mega Gengar in Mega Raids, on now until today 10 PM local time",
            PogoEvents.sentence(items.getValue("Mega Gengar in Mega Raids"), clock),
        )
    }

    @Test
    fun theToolSpeaksAtMostThreeAndTheBriefingIncludesIt() = runBlocking {
        val result = PogoEventsTool({ feed }, clock).run(emptyMap())
        assertTrue(result.ok)
        assertTrue(result.spoken, result.spoken.startsWith("Pokémon GO: Ho-Oh Raid Hour"))
        assertTrue("pogo.events" in Routines.DEFAULTS.getValue("good morning").map { it.tool })
        assertTrue("weather.get" in Routines.DEFAULTS.getValue("good morning").map { it.tool })
    }

    @Test
    fun askingAboutPokemonGoReachesTheTool() {
        val rules = ToolRules()
        for (p in listOf("pokemon go events", "what's on in pokémon go today", "any pogo events")) {
            assertEquals(p, "pogo.events", rules.match(p)?.tool)
        }
        assertEquals("routine.run", rules.match("morning briefing")?.tool)
    }
}
