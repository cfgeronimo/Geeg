package app.geeg.commands

import app.geeg.keys.ApiKey
import app.geeg.providers.HomeNetwork
import app.geeg.settings.Defaults
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/** What running a command ended with. [message] is plain words for the owner. */
sealed interface CommandResult {
    val message: String

    data class Done(override val message: String) : CommandResult
    data class Failed(override val message: String) : CommandResult
}

fun interface CommandRunner {
    suspend fun run(command: Command): CommandResult
}

/** Sends a command to the Geeg hub on the laptop, which runs the matching fixed tool. */
class HubCommandRunner(
    private val network: HomeNetwork,
    private val token: suspend () -> ApiKey?,
    private val hubUrl: String = Defaults.LAPTOP_HUB_URL,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) : CommandRunner {

    private val http = OkHttpClient.Builder()
        .connectTimeout(3, TimeUnit.SECONDS)
        .readTimeout(180, TimeUnit.SECONDS)
        .build()

    override suspend fun run(command: Command): CommandResult {
        if (!network.onWifi()) return CommandResult.Failed("That needs the laptop, and it is only used on home Wi-Fi.")
        val key = token() ?: return CommandResult.Failed("Add the laptop's token in Settings first.")
        val body = JsonObject(
            buildMap {
                put("name", JsonPrimitive(command.name.id))
                command.arg?.let { put("arg", JsonPrimitive(it)) }
            },
        ).toString()
        val request = Request.Builder()
            .url("$hubUrl/commands")
            .header("Authorization", "Bearer ${key.value}")
            .post(body.toRequestBody("application/json".toMediaType()))
            .build()
        return withContext(io) {
            try {
                http.newCall(request).execute().use { response ->
                    val reply = response.body?.string().orEmpty()
                    when {
                        response.code == 401 || response.code == 403 ->
                            CommandResult.Failed("The laptop did not accept Geeg's token.")
                        !response.isSuccessful -> CommandResult.Failed(errorOf(reply) ?: "The laptop could not do that.")
                        okOf(reply) -> CommandResult.Done(command.doneMessage())
                        else -> CommandResult.Failed(errorOf(reply) ?: "The laptop could not do that.")
                    }
                }
            } catch (e: IOException) {
                CommandResult.Failed("Could not reach the laptop.")
            }
        }
    }

    private fun okOf(reply: String): Boolean =
        runCatching { Json.parseToJsonElement(reply).jsonObject["ok"]?.jsonPrimitive?.booleanOrNull }.getOrNull() == true

    private fun errorOf(reply: String): String? =
        runCatching { Json.parseToJsonElement(reply).jsonObject["error"]?.jsonPrimitive?.contentOrNull }.getOrNull()
}
