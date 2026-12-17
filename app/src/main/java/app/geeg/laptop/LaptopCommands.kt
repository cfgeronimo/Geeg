package app.geeg.laptop

import app.geeg.commands.Command
import app.geeg.commands.CommandResult
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * Media and home commands run by the Geeg Laptop app itself, no model (docs/COMMANDS.md section 15,
 * finish plan step 3 item 9): movies and shows on the Apple TV, the media server's status, Spotify
 * through the laptop. POST /commands with the phone token, over the hand-off routes. [post] returns
 * (HTTP status, body), or null when hand-off is off, not linked, or no route answered.
 */
class LaptopCommands(private val post: suspend (String) -> Pair<Int, String>?) {

    /** Sends what cfg said, as said. The laptop's one-sentence answer, or null to let the phone handle it. */
    suspend fun said(text: String): String? {
        val (code, body) = post(JsonObject(mapOf("text" to JsonPrimitive(text))).toString()) ?: return null
        if (code == 401 || code == 403) return "The laptop did not accept Geeg's token."
        val json = parse(body) ?: return null
        val output = json["output"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        val ok = json["ok"]?.jsonPrimitive?.booleanOrNull == true
        return when {
            output.isNotEmpty() -> output
            ok -> "Done."
            // The laptop did not see a command in it: the phone carries on as before.
            else -> json["error"]?.jsonPrimitive?.contentOrNull?.takeIf { code != 404 && code != 400 }
        }
    }

    /** Runs one of Geeg's fixed commands by name. Null when the laptop app can't be used, so the old hub is tried. */
    suspend fun named(command: Command): CommandResult? {
        val request = JsonObject(
            buildMap {
                put("name", JsonPrimitive(command.name.id))
                command.arg?.let { put("arg", JsonPrimitive(it)) }
            },
        ).toString()
        val (code, body) = post(request) ?: return null
        if (code == 401 || code == 403) return CommandResult.Failed("The laptop did not accept Geeg's token.")
        val json = parse(body)
        val output = json?.get("output")?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
        return if (json?.get("ok")?.jsonPrimitive?.booleanOrNull == true) {
            CommandResult.Done(output.ifEmpty { command.doneMessage() })
        } else {
            CommandResult.Failed(output.ifEmpty { json?.get("error")?.jsonPrimitive?.contentOrNull ?: "The laptop could not do that." })
        }
    }

    private fun parse(body: String): JsonObject? = runCatching { Json.parseToJsonElement(body).jsonObject }.getOrNull()

    companion object {
        /** Films wait for the Apple TV to really start. */
        const val READ_TIMEOUT_MS = 220_000

        /** Requests about films, shows, the TV or the media server (not music). */
        private val MEDIA = Regex(
            """\b(movie|film|episode|series|tv|apple tv|jelly ?fin|moonfin|media server|home ?hub)\b|\b(?:tv |the |a |my |this |that |next )shows?\b|\bwhat (was|am) i watch(?:ing|in)\b|\b(keep|continue|resume) watching\b|^watch\b""",
            RegexOption.IGNORE_CASE,
        )

        fun isMedia(request: String): Boolean = MEDIA.containsMatchIn(request.trim())
    }
}
