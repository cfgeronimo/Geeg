package app.geeg.providers

import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.coroutineContext

/**
 * What Geeg is doing right now, in a few plain words ("Checking your projects", "Asking ChatGPT"),
 * so the chat and the call can show it while cfg waits, the way Claude and ChatGPT do. Put it in
 * the coroutine context of a reply; each stage reports through [step]. Without it, steps go nowhere.
 */
class Progress(val onStep: (String) -> Unit) : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<Progress>
}

/** Tells the screen what is happening now; does nothing when nobody is listening. */
suspend fun step(text: String) {
    runCatching { coroutineContext[Progress]?.onStep?.invoke(text) }
}

/** Plain words for each stage of a reply. */
object Steps {
    const val MEMORY = "Checking memory and projects"
    const val TOOLS = "Looking for the right tool"
    const val CHOOSING_TOOL = "Choosing a tool"
    const val READING = "Reading the conversation"
    const val WRITING = "Writing"
    const val LOADING_MODEL = "Waking up the phone model"

    fun asking(provider: Provider): String =
        if (provider == Provider.ON_PHONE) READING else "Asking ${provider.displayName}"

    /** "Checking the weather" for weather.now, and so on; anything else is "Using <tool>". */
    fun forTool(tool: String): String {
        val group = tool.substringBefore('.')
        return TOOL_STEPS[tool] ?: TOOL_STEPS[group] ?: "Using ${tool.replace('.', ' ')}"
    }

    private val TOOL_STEPS = mapOf(
        "time" to "Checking the time",
        "calc" to "Working it out",
        "device" to "Changing a phone setting",
        "weather" to "Checking the weather",
        "calendar" to "Looking at your calendar",
        "alarm" to "Setting it up",
        "timer" to "Setting a timer",
        "note" to "Looking at your notes",
        "app" to "Opening the app",
        "status" to "Checking the phone",
        "notifications" to "Reading your notifications",
        "pogo" to "Looking up Pokémon GO events",
        "media" to "Controlling what's playing",
        "spotify" to "Talking to Spotify",
        "music" to "Starting the music",
        "youtube" to "Looking on YouTube",
        "link" to "Opening the page",
        "maps" to "Looking at the map",
        "clipboard" to "Using the clipboard",
        "file" to "Looking at your files",
        "photo" to "Looking at your photos",
        "screen" to "Reading the screen",
        "phone" to "Getting the phone ready",
        "routine" to "Running your routine",
        "web" to "Searching the web",
        "termux" to "Running it on the phone",
    )
}
