package app.geeg

import android.content.Context
import app.geeg.mind.MemoryCategory
import app.geeg.mind.MemoryStore

/**
 * Finish plan step 8: what is different in the test-farm build (package app.geeg.test) that runs
 * on the worker phones. It is kept apart from the live setup: made-up memory only, the laptop
 * sandbox port, no root grants, and it refuses to start on the N30. Remove: delete this file, the
 * "farm" build type and app/src/androidTest.
 */
object Farm {
    const val ON: Boolean = BuildConfig.FARM

    /** Set by a farm test run (`-e model <file>.gguf`): the model file to load whatever the settings say. */
    @Volatile var modelFile: String? = null

    /** The N30's model name; the live phone is never a test device. */
    const val LIVE_MODEL = "CPH2513"

    fun isLivePhone(model: String?): Boolean = model.orEmpty().trim().equals(LIVE_MODEL, ignoreCase = true)

    /** Made-up memory, so tests have something to find. Nothing here is about a real person. */
    val SEED = listOf(
        MemoryCategory.FACT to "The test garage code is 4421",
        MemoryCategory.PREFERENCE to "Testy likes oat milk in coffee",
        MemoryCategory.PERSON to "Sam Sample is the made-up plumber, 555 0100",
        MemoryCategory.NOTE to "Test shelves are 40 cm deep",
        MemoryCategory.EVENT to "The pretend beach day is on Saturday",
    )

    /** Adds [SEED] once per install. */
    fun seed(context: Context, memory: MemoryStore, now: Long = System.currentTimeMillis()) {
        val prefs = context.getSharedPreferences("geeg_farm", Context.MODE_PRIVATE)
        if (prefs.getBoolean("seeded", false)) return
        SEED.forEach { (category, text) -> memory.add(category, text, now) }
        prefs.edit().putBoolean("seeded", true).apply()
    }
}
