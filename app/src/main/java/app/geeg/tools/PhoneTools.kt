package app.geeg.tools

import android.content.Context
import app.geeg.assist.AssistSettingsStore
import app.geeg.local.LocalEngine
import app.geeg.local.LocalText
import app.geeg.local.PhoneModel
import app.geeg.local.PhoneModelFiles
import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import app.geeg.router.RouteResult
import app.geeg.settings.SettingsStore
import java.time.Clock
import kotlin.coroutines.cancellation.CancellationException

/**
 * The phone tools, wired for the chat. When the "Phone tools" switch is on, each new message is
 * offered to the tools first; anything that isn't a tool goes on to [fallback] (the model router).
 * Remove: switch off, then delete `app.geeg.tools` and its lines in AppContainer.
 */
class PhoneTools(
    context: Context,
    private val switches: AssistSettingsStore,
    private val engine: LocalEngine,
    private val files: PhoneModelFiles,
    private val settings: SettingsStore,
    private val fallback: suspend (List<ChatMessage>, Provider?) -> RouteResult,
    /** Where notes are kept; the app passes notes that are also filed in sorted memory. */
    notes: NotesStore = SqliteNotes(context),
    /** Told when a tool fails for a request (lessons learned). */
    private val onFailed: suspend (request: String, tool: String, said: String) -> Unit = { _, _, _ -> },
) {
    private val routines = Routines()

    private val clock = Clock.systemDefaultZone()

    val registry = ToolRegistry(
        Wave1.tools(
            clock = clock,
            alarms = AndroidAlarms(context),
            apps = AndroidApps(context),
            device = AndroidDevice(context),
            media = AndroidMedia(context),
            clipboard = AndroidClipboard(context),
            status = AndroidStatus(context),
            routines = routines,
        ) + Wave2.tools(
            clock = clock,
            music = AndroidMusic(context),
            http = OkHttpGet(),
            location = AndroidLocation(context),
            calendar = AndroidCalendar(context),
            phone = AndroidPhone(context),
            notifications = AndroidNotifications(context),
            notes = notes,
        ) + Wave3.tools(
            files = AndroidFiles(context),
            ocr = MlKitTextReader(context),
            screen = AndroidScreenText(),
            maps = AndroidMaps(context),
            location = AndroidLocation(context),
            termux = AndroidTermux(context),
            translator = { text, language -> askPlain("Translate into $language. Reply with the translation only.\n\n$text", 160) },
        ),
    )

    /** The tool log (files/tool_log.tsv). */
    val log = ToolLog(java.io.File(context.filesDir, "tool_log.tsv"))

    val runner = ToolRunner(registry, ToolRules(), ::askModel).also {
        routines.runner = it
        it.onRan = log::add
    }

    suspend fun send(conversation: List<ChatMessage>, pick: Provider?): RouteResult {
        val latest = conversation.lastOrNull()?.takeIf { it.role == ChatMessage.Role.USER }?.text
        if (latest == null || pick != null && pick != Provider.ON_PHONE || !switches.get().phoneTools) {
            return fallback(conversation, pick)
        }
        return when (val o = runner.handle(latest)) {
            is ToolRunner.Outcome.Ran -> answer(o.result.screen).also { failed(latest, o) }
            is ToolRunner.Outcome.NeedsYes -> answer(o.question)
            is ToolRunner.Outcome.Cancelled -> answer(o.spoken)
            ToolRunner.Outcome.NotATool -> fallback(conversation, pick)
        }
    }

    /**
     * For the voice call: the tools' spoken answer, or null when it isn't a tool or the switch is
     * off. Only the instant rule table is used, so a call turn never waits on a model-picked tool.
     */
    suspend fun spoken(request: String): String? {
        if (!switches.get().phoneTools) return null
        return when (val o = runner.handle(request, useModel = false)) {
            is ToolRunner.Outcome.Ran -> o.result.spoken.also { failed(request, o) }
            is ToolRunner.Outcome.NeedsYes -> o.question
            is ToolRunner.Outcome.Cancelled -> o.spoken
            ToolRunner.Outcome.NotATool -> null
        }
    }

    private suspend fun failed(request: String, o: ToolRunner.Outcome.Ran) {
        if (!o.result.ok) runCatching { onFailed(request, o.call.tool, o.result.spoken) }
    }

    private fun answer(text: String) = RouteResult.Answered(text, Provider.ON_PHONE, MODEL_LABEL, emptyList())

    /** Thinking off for tool calls (cfg's rule): a short answer budget and a plain JSON prompt. */
    private suspend fun askModel(prompt: String, grammar: String): String? = askPlain(prompt, MAX_CALL_TOKENS, SYSTEM)

    private suspend fun askPlain(prompt: String, maxTokens: Int, system: String = PLAIN): String? {
        val model = PhoneModel.byId(settings.get(Provider.ON_PHONE).modelId)
        val file = files.fileFor(model) ?: return null
        return try {
            LocalText.clean(engine.chat(file, listOf("system" to system, "user" to prompt), maxTokens))
        } catch (e: CancellationException) {
            throw e
        } catch (e: IllegalStateException) {
            null
        }
    }

    companion object {
        const val MODEL_LABEL = "phone tools"
        const val MAX_CALL_TOKENS = 96
        const val PLAIN = "You are a precise helper. Answer briefly. Do not think out loud."
        const val SYSTEM = "You turn a request into one tool call. Reply with JSON only. Do not think out loud."
    }
}
