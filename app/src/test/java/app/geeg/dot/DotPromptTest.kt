package app.geeg.dot

import app.geeg.call.CALL_RULES
import app.geeg.mind.Persona
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** What the phone's model is told while the conductor is on, with a laptop and without one. */
class DotPromptTest {

    @Test
    fun withALaptopTheModelIsToldWorkIsHandedOffAndNeverToClaimIt() {
        val rules = DotPrompt.call(laptop = true)
        assertTrue(rules.startsWith(CALL_RULES))
        assertTrue("laptop" in rules && "never make up a result" in rules)
    }

    @Test
    fun onItsOwnTheModelIsToldToDoTheWorkItselfAndNeverToPromiseALaptop() {
        val rules = DotPrompt.call(laptop = false)
        assertTrue(rules.startsWith(CALL_RULES))
        assertTrue("no laptop" in rules)
        assertFalse("put the laptop on that" in rules)
    }

    @Test
    fun onItsOwnThePersonasLineAboutLaptopJobsIsTakenOut() {
        // Geeg's persona tells the model to say it will hand a big build to the laptop. With no laptop
        // that would be a promise nobody keeps, so the line goes; everything else stays as it is.
        assertTrue("the persona changed: update DotPrompt.PERSONA_LAPTOP_LINE", DotPrompt.PERSONA_LAPTOP_LINE in Persona.PROMPT)
        val base = Persona.PROMPT + "\n" + DotPrompt.call(laptop = false)
        val alone = DotPrompt.alone(base)
        assertFalse("laptop job" in alone)
        assertEquals(base.length - DotPrompt.PERSONA_LAPTOP_LINE.length - 1, alone.length)
        assertTrue(alone.startsWith(Persona.PROMPT.substringBefore(DotPrompt.PERSONA_LAPTOP_LINE).trimEnd('\n')))
        // A prompt without that line is left alone.
        assertEquals("You are Geeg.", DotPrompt.alone("You are Geeg."))
    }

    @Test
    fun theFirstHelloSaysOnlyWhatIsTrue() {
        assertTrue("laptop" in DotPrompt.hello(laptop = true))
        assertFalse("laptop" in DotPrompt.hello(laptop = false))
        assertTrue(DotPrompt.hello(laptop = false).startsWith("Hi, I'm Geegee."))
    }
}
