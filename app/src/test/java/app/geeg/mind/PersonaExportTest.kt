package app.geeg.mind

import java.io.File
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Writes the exact "Smart conversation" system prompt to build/persona_prompt.txt, so
 * tools/phone-eval can score the phone model with it (eval_phone_model.py --persona).
 */
class PersonaExportTest {
    @Test
    fun exportsThePersonaPromptForThePhoneEval() {
        val out = File("build/persona_prompt.txt")
        out.parentFile?.mkdirs()
        out.writeText(Persona.PROMPT)
        assertTrue(out.readText().startsWith(app.geeg.local.LOCAL_SYSTEM_PROMPT))
        // The app's own prompt with Smart conversation off: the fair control for the persona.
        File("build/plain_prompt.txt").writeText(app.geeg.local.LOCAL_SYSTEM_PROMPT)
    }
}
