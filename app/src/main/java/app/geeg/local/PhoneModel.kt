package app.geeg.local

import java.io.File

/**
 * The abliterated models Geeg can run on the phone. The file goes in the app's model folder
 * ([PhoneModelFiles.folder]), copied there from the laptop with adb.
 */
enum class PhoneModel(val id: String, val displayName: String, val fileName: String, val approxGigabytes: String) {
    QWEN35_4B(
        id = "qwen3.5-4b-abliterated",
        displayName = "Qwen3.5 4B (abliterated)",
        fileName = "Huihui-Qwen3.5-4B-abliterated.Q4_K_M.gguf",
        approxGigabytes = "2.7",
    ),
    GEMMA4_E2B(
        id = "gemma-4-e2b-abliterated",
        displayName = "Gemma 4 E2B (abliterated)",
        fileName = "Huihui-gemma-4-E2B-it-abliterated.Q4_K_M.gguf",
        approxGigabytes = "3",
    ),
    ;

    companion object {
        val DEFAULT = QWEN35_4B

        fun byId(id: String): PhoneModel = entries.firstOrNull { it.id == id } ?: DEFAULT
    }
}

/** Where the model files live, and which are there. */
interface PhoneModelFiles {
    /** The folder to copy model files into, as a path the owner can type into adb. */
    val folder: String

    fun fileFor(model: PhoneModel): File? = File(folder, model.fileName).takeIf { it.isFile && it.length() > 0 }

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
