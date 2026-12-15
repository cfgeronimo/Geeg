package app.geeg.local

import java.io.File

/**
 * The abliterated models Geeg can run on the phone. The file goes in the app's model folder
 * ([PhoneModelFiles.folder]), copied there from the laptop with adb. [fileName] is the preferred
 * file; [fallbackFileNames] are used when it is missing. Q4_0 comes first: llama.cpp repacks it for
 * the N30's ARM cores, and it measured faster at the same or better scores
 * (docs/PHONE_MODEL_MEASURED.md, 2026-12-15).
 */
enum class PhoneModel(
    val id: String,
    val displayName: String,
    val fileName: String,
    val approxGigabytes: String,
    val fallbackFileNames: List<String> = emptyList(),
) {
    QWEN35_4B(
        id = "qwen3.5-4b-abliterated",
        displayName = "Qwen3.5 4B (abliterated)",
        fileName = "Huihui-Qwen3.5-4B-abliterated.i1-Q4_0.gguf",
        approxGigabytes = "2.5",
        fallbackFileNames = listOf("Huihui-Qwen3.5-4B-abliterated.Q4_K_M.gguf"),
    ),
    GEMMA4_E2B(
        id = "gemma-4-e2b-abliterated",
        displayName = "Gemma 4 E2B (abliterated)",
        fileName = "Huihui-gemma-4-E2B-it-abliterated.i1-Q4_0.gguf",
        approxGigabytes = "3.4",
        fallbackFileNames = listOf("Huihui-gemma-4-E2B-it-abliterated.Q4_K_M.gguf"),
    ),
    ;

    /** Every file name that counts as this model, preferred first. */
    val fileNames: List<String> get() = listOf(fileName) + fallbackFileNames

    companion object {
        /** On the N30: first word 0.4 s and 19/20 commands, against Qwen's 1.4 s and 19/20. */
        val DEFAULT = GEMMA4_E2B

        fun byId(id: String): PhoneModel = entries.firstOrNull { it.id == id } ?: DEFAULT
    }
}

/** Where the model files live, and which are there. */
interface PhoneModelFiles {
    /** The folder to copy model files into, as a path the owner can type into adb. */
    val folder: String

    fun fileFor(model: PhoneModel): File? =
        model.fileNames.asSequence().map { File(folder, it) }.firstOrNull { it.isFile && it.length() > 0 }

    companion object {
        /** No folder at all: every model is missing. For tests. */
        val None = object : PhoneModelFiles {
            override val folder: String = "/nonexistent"
        }
    }
}

/** The app's external files folder, e.g. /sdcard/Android/data/app.geeg/files/models. */
class AppPhoneModelFiles(private val dir: File) : PhoneModelFiles {
    override val folder: String get() = dir.also { it.mkdirs() }.absolutePath
}
