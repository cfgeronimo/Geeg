package app.geeg.local

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class PhoneModelFilesTest {
    @get:Rule
    val dir = TemporaryFolder()

    private val files by lazy { AppPhoneModelFiles(dir.root) }

    private fun put(name: String) = File(dir.root, name).apply { writeText("gguf") }

    @Test
    fun theOlderFileIsUsedWhenThePreferredOneIsMissing() {
        val old = put(PhoneModel.QWEN35_4B.fallbackFileNames.single())
        assertEquals(old, files.fileFor(PhoneModel.QWEN35_4B))
    }

    @Test
    fun thePreferredFileWinsWhenBothAreThere() {
        put(PhoneModel.GEMMA4_E2B.fallbackFileNames.single())
        val preferred = put(PhoneModel.GEMMA4_E2B.fileName)
        assertEquals(preferred, files.fileFor(PhoneModel.GEMMA4_E2B))
    }

    @Test
    fun emptyOrMissingFilesDoNotCount() {
        File(dir.root, PhoneModel.GEMMA4_E2B.fileName).writeText("")
        assertNull(files.fileFor(PhoneModel.GEMMA4_E2B))
    }
}
