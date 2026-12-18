package app.geeg.settings

import app.geeg.local.PhoneModel
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Geegee must answer the first time it is opened. On the N30 (Dec 18) it said "No model could
 * answer just now": the settings started on Qwen3.5 4B while the install had copied Geeg's model,
 * Gemma 4 E2B. The model Geegee starts on and the file its install copies are the same one.
 */
class GeegeeDefaultsTest {

    @Test
    fun geegeeStartsOnThePhoneModelThatIsMeasuredFastestAndGeegKeepsItsOwnDefault() {
        assertEquals(PhoneModel.DEFAULT.id, Defaults.phoneModelId(geegee = true))
        assertEquals("qwen3.5-4b-abliterated", Defaults.phoneModelId(geegee = false))
    }

    @Test
    fun theInstallCopiesExactlyTheModelFileGeegeeStartsOn() {
        val script = File("../tools/geegee-install.ps1").readText()
        val model = PhoneModel.byId(Defaults.phoneModelId(geegee = true))
        assertTrue(model.fileName, "\$PhoneModelFile = \"${model.fileName}\"" in script)
    }
}
