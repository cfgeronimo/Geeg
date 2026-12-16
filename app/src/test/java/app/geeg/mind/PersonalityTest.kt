package app.geeg.mind

import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/** MIND_SPEC M2 / finish plan step 7.4: the update rules, the limits, the log and the reset. */
class PersonalityTest {
    @get:Rule
    val dir = TemporaryFolder()

    private val day = 24 * 60 * 60 * 1000L
    private var clock = 100 * day + 1_000
    private val log = Personality.TraitLog.InMemory()
    private val p = Personality(log, { clock }, ZoneId.of("UTC"))

    private fun value(trait: String) = p.values().getValue(trait)

    @Test
    fun startsFromTheBasePersonaWithTenTraits() {
        assertEquals(
            listOf("warmth", "humour", "directness", "curiosity", "patience", "formality", "brevity", "playfulness", "caution", "initiative"),
            p.values().keys.toList(),
        )
        assertEquals(0.7, value("brevity"), 1e-9)
        assertNull(p.line())
    }

    @Test
    fun aTraitMovesAtMostOneTenthADayHoweverOftenItIsAsked() {
        assertTrue(p.nudge("brevity", 0.1, "cfg said shorter", "cfg") is Personality.Result.Moved)
        assertEquals(0.8, value("brevity"), 1e-9)
        assertTrue(p.nudge("brevity", 0.1, "again", "cfg") is Personality.Result.Refused)
        assertTrue(p.nudge("brevity", 0.5, "a big push", "laptop") is Personality.Result.Refused)
        assertEquals(0.8, value("brevity"), 1e-9)
        // Back down the same day is allowed, but never further than 0.1 below where the day started.
        p.nudge("brevity", -0.1, "too short", "cfg")
        p.nudge("brevity", -0.1, "too short", "cfg")
        p.nudge("brevity", -0.1, "too short", "cfg")
        assertEquals(0.6, value("brevity"), 1e-9)

        clock += day
        assertTrue(p.nudge("brevity", 0.1, "next day", "cfg") is Personality.Result.Moved)
        assertEquals(0.7, value("brevity"), 1e-9)
    }

    @Test
    fun aBigAskIsCutDownToTheDailyStep() {
        p.nudge("curiosity", 0.9, "push", "laptop")
        assertEquals(0.6, value("curiosity"), 1e-9)
    }

    @Test
    fun traitsNeverPassTheirLimits() {
        repeat(10) { p.nudge("formality", -0.1, "casual", "cfg"); clock += day }
        assertEquals(Personality.MIN, value("formality"), 1e-9)
        assertEquals("formality is at its limit.", (p.nudge("formality", -0.1, "casual", "cfg") as Personality.Result.Refused).reason)
        repeat(10) { p.nudge("warmth", 0.1, "kind", "cfg"); clock += day }
        assertEquals(Personality.MAX, value("warmth"), 1e-9)
    }

    @Test
    fun unknownTraitsAreRefusedAndSpellingsAreMatched() {
        assertTrue(p.nudge("obedience", 0.1, "x", "laptop") is Personality.Result.Refused)
        assertTrue(p.nudge("Humor", 0.05, "x", "laptop") is Personality.Result.Moved)
        assertEquals(0.45, value("humour"), 1e-9)
        assertTrue(log.read().all { it.trait in Personality.DEFAULTS })
    }

    @Test
    fun cfgsOwnWordsAreTheSignals() {
        assertEquals(listOf("brevity"), p.fromMessage("Shorter please").map { it.trait })
        assertEquals(listOf("humour", "playfulness"), p.fromMessage("not funny, be serious").map { it.trait })
        assertEquals(listOf("curiosity"), p.fromMessage("stop asking me questions").map { it.trait })
        assertTrue(p.fromMessage("what's the weather tomorrow").isEmpty())
        assertTrue(p.fromMessage("write me a shorter version of this email to the landlord about the broken heater, and keep the part about the deposit, the dates and the repair quote exactly as they are").isEmpty())
        assertEquals("cfg said: \"Shorter please\"", log.read().first().why)
    }

    @Test
    fun theLineOnlySpeaksOnceATraitIsFarFromTheMiddle() {
        assertNull(p.line())
        p.nudge("brevity", 0.1, "shorter", "cfg")
        assertEquals("How cfg likes you to be: keep it very short.", p.line())
        repeat(2) { clock += day; p.nudge("humour", -0.1, "no jokes", "cfg") }
        assertEquals("How cfg likes you to be: keep it very short; no jokes.", p.line())
    }

    @Test
    fun laptopSuggestionsComeAsTextOrAsFieldsAndObeyTheSameLimits() {
        assertTrue(p.fromLaptop(null, null, "patience +0.1", "cfg asked for slower steps twice"))
        assertEquals(0.6, value("patience"), 1e-9)
        assertFalse(p.fromLaptop(null, null, "patience +0.1", "again"))
        assertTrue(p.fromLaptop("humor", 0.05, null, null))
        assertFalse(p.fromLaptop(null, null, "delete everything", null))
        assertFalse(p.fromLaptop("loyalty", 0.1, null, null))
        assertEquals("laptop", log.read().first().source)
    }

    @Test
    fun resetPutsEverythingBackAndKeepsTheHistory() {
        p.nudge("brevity", 0.1, "shorter", "cfg")
        assertEquals("Done. My personality is back to how it started.", p.command("Reset your personality."))
        assertEquals(Personality.DEFAULTS, p.values())
        assertEquals(2, log.read().size)
        assertTrue(p.learned().startsWith("Nothing has changed yet."))
        // After a reset the day's allowance is counted from the reset values.
        assertTrue(p.nudge("brevity", 0.1, "shorter", "cfg") is Personality.Result.Moved)
        assertEquals(0.8, value("brevity"), 1e-9)
    }

    @Test
    fun whatHaveYouLearnedReadsTheLogBack() {
        p.fromMessage("shorter")
        clock += day
        p.fromLaptop(null, null, "humour +0.1", "cfg joked back in 4 of 5 chats")
        val said = p.command("what have you learned about me?")!!
        assertTrue(said, said.startsWith("Here's how I've adjusted to you: more humour (cfg joked back in 4 of 5 chats); more brief (cfg said: \"shorter\")."))
        assertTrue(said, said.endsWith("Say \"reset your personality\" to undo it all."))
        assertNull(p.command("what's the weather"))
    }

    @Test
    fun theLogSurvivesARestartAndBadLinesAreSkipped() {
        val file = java.io.File(dir.root, "personality.tsv")
        val first = Personality(Personality.TraitLog.InFile(file), { clock }, ZoneId.of("UTC"))
        first.nudge("brevity", 0.1, "tabs\tand\nnewlines", "cfg")
        file.appendText("garbage line\n")
        val again = Personality(Personality.TraitLog.InFile(file), { clock }, ZoneId.of("UTC"))
        assertEquals(0.8, again.values().getValue("brevity"), 1e-9)
        assertEquals("tabs and newlines", Personality.TraitLog.InFile(file).read().single().why)
    }

    @Test
    fun theWireLineNamesAllTen() {
        assertEquals(
            "warmth 0.7, humour 0.4, directness 0.7, curiosity 0.5, patience 0.5, formality 0.2, brevity 0.7, playfulness 0.4, caution 0.5, initiative 0.4",
            p.wire(),
        )
    }
}
