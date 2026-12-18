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
    private val routines = Routines(store = RoutineStore.InFile(java.io.File(context.filesDir, "routines.tsv")))

    private val clock = Clock.systemDefaultZone()

    /** The agent switch as it was at the last request (read from [switches] before each one). */
    @Volatile private var agentOn = false
    private val mediaApps = app.geeg.agent.AndroidMediaApps(context)
    private val musicChoice = app.geeg.agent.PrefsMusicChoice(context)
    private val apps = AndroidApps(context) { app.geeg.agent.MusicPick.pick(mediaApps.players(), musicChoice.get()) }

    /** The apps on the phone, asked for at most twice a minute (the rule table reads them on every request). */
    private var appsAt = 0L
    private var appsList: List<InstalledApp> = emptyList()
    @Synchronized
    private fun installedApps(): List<InstalledApp> {
        val now = android.os.SystemClock.elapsedRealtime()
        if (appsList.isEmpty() || now - appsAt > 30_000) {
            appsList = runCatching { apps.installed() }.getOrDefault(appsList)
            appsAt = now
        }
        return appsList
    }

    val registry = ToolRegistry(
        Wave1.tools(
            clock = clock,
            // The farm build (worker phones) never sets a real alarm or timer, so nothing rings on a test phone.
            alarms = if (app.geeg.Farm.ON) NoAlarms else AndroidAlarms(context),
            apps = apps,
            device = AndroidDevice(context),
            media = AndroidMedia(context),
            clipboard = AndroidClipboard(context),
            status = AndroidStatus(context),
            routines = routines,
            otherAppNames = { name, installed -> if (agentOn) app.geeg.agent.AppNames.resolve(name, installed, apps::defaultFor) else null },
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
        ) + Wave4.tools(AndroidScreenControl()) + listOf(
            // The agent switch (app.geeg.agent): music in the app cfg uses, YouTube, links.
            app.geeg.agent.MusicPlay(mediaApps, musicChoice),
            app.geeg.agent.MusicUse(mediaApps, musicChoice),
            app.geeg.agent.YouTubePlay(app.geeg.agent.OkPageHttp(), mediaApps),
            app.geeg.agent.LinkOpen(mediaApps),
        ),
        // With the agent on, music goes to the music app and Spotify's own tool steps aside; with it off the agent's tools do not exist.
        off = { if (agentOn) AGENT_REPLACES else AGENT_TOOLS },
    )

    /** The tool log (files/tool_log.tsv). */
    val log = ToolLog(java.io.File(context.filesDir, "tool_log.tsv"))

    val runner = ToolRunner(registry, ToolRules(agent = { agentOn }, apps = ::installedApps), ::askModel).also {
        routines.runner = it
        it.onRan = log::add
    }

    suspend fun send(conversation: List<ChatMessage>, pick: Provider?): RouteResult {
        val latest = conversation.lastOrNull()?.takeIf { it.role == ChatMessage.Role.USER }?.text
        val on = switches.get()
        agentOn = on.agent
        if (latest == null || pick != null && pick != Provider.ON_PHONE || !on.phoneTools) {
            return fallback(conversation, pick)
        }
        saveRoutine(latest)?.let { return answer(it) }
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
        val on = switches.get()
        agentOn = on.agent
        if (!on.phoneTools) return null
        saveRoutine(request)?.let { return it }
        return when (val o = runner.handle(request, useModel = false).also(::note)) {
            is ToolRunner.Outcome.Ran -> o.result.spoken.also { failed(request, o) }
            is ToolRunner.Outcome.NeedsYes -> o.question
            is ToolRunner.Outcome.Cancelled -> o.spoken
            ToolRunner.Outcome.NotATool -> null
        }
    }

    /** One line in logcat per spoken request the tools took (tag GeegCall): which tool, and whether it worked. */
    private fun note(o: ToolRunner.Outcome) {
        val line = when (o) {
            is ToolRunner.Outcome.Ran -> "tools: ${o.call.tool} ${if (o.result.ok) "ok" else "failed"}"
            is ToolRunner.Outcome.NeedsYes -> "tools: ${o.call.tool} asks first"
            is ToolRunner.Outcome.Cancelled -> "tools: answered without a tool"
            ToolRunner.Outcome.NotATool -> return
        }
        runCatching { android.util.Log.i("GeegCall", line) }
    }

    /**
     * For the conductor's typed thread: like [spoken], only the instant rule table, but with the
     * answer as it is shown on screen. Null when it isn't a tool or the switch is off.
     */
    suspend fun shown(request: String): String? {
        val on = switches.get()
        agentOn = on.agent
        if (!on.phoneTools) return null
        saveRoutine(request)?.let { return it }
        return when (val o = runner.handle(request, useModel = false)) {
            is ToolRunner.Outcome.Ran -> o.result.screen.also { failed(request, o) }
            is ToolRunner.Outcome.NeedsYes -> o.question
            is ToolRunner.Outcome.Cancelled -> o.spoken
            ToolRunner.Outcome.NotATool -> null
        }
    }

    /** "save that as a routine called X": the tools that just worked become routine X (base memory "D"). */
    private fun saveRoutine(request: String): String? {
        val m = SAVE_ROUTINE.find(request.trim().trimEnd('.', '!')) ?: return null
        val name = m.groupValues[1].trim()
        val calls = runner.recentCalls()
        if (calls.isEmpty()) return "There's nothing from the last few minutes to save yet."
        routines.save(name, calls)
        return "Saved $name: ${calls.joinToString(", ") { it.tool }}. Say \"run my $name routine\"."
    }

    private suspend fun failed(request: String, o: ToolRunner.Outcome.Ran) {
        if (!o.result.ok) {
            app.geeg.router.AnswerPath.toolFailed()
            runCatching { onFailed(request, o.call.tool, o.result.spoken) }
        }
    }

    private fun answer(text: String) = RouteResult.Answered(text, Provider.ON_PHONE, MODEL_LABEL, emptyList())

    /** Thinking off for tool calls (cfg's rule): a short answer budget and a plain JSON prompt. */
    private suspend fun askModel(prompt: String, grammar: String): String? = askPlain(prompt, MAX_CALL_TOKENS, SYSTEM, grammar)

    private suspend fun askPlain(prompt: String, maxTokens: Int, system: String = PLAIN, grammar: String? = null): String? {
        val model = PhoneModel.byId(settings.get(Provider.ON_PHONE).modelId)
        val file = files.fileFor(model) ?: return null
        return try {
            val messages = listOf("system" to system, "user" to prompt)
            // The grammar only lets the model write a call to one of the group's tools (or "none").
            LocalText.clean(if (grammar == null) engine.chat(file, messages, maxTokens) else engine.chatGrammar(file, messages, maxTokens, grammar))
        } catch (e: CancellationException) {
            throw e
        } catch (e: IllegalStateException) {
            null
        }
    }

    companion object {
        private val SAVE_ROUTINE = Regex(
            """^(?:save|remember) (?:that|this|these steps|those steps|what you just did) as (?:a |my )?routine (?:called |named )?(.+)$""",
            RegexOption.IGNORE_CASE,
        )
        /** The agent's own tools; they do not exist while its switch is off. */
        val AGENT_TOOLS = setOf("music.play", "music.use", "youtube.play", "link.open")

        /** What the agent's tools replace while its switch is on. */
        val AGENT_REPLACES = setOf("spotify.play")
        const val MODEL_LABEL = "phone tools"
        const val MAX_CALL_TOKENS = 96
        const val PLAIN = "You are a precise helper. Answer briefly. Do not think out loud."
        const val SYSTEM = "You turn a request into one tool call. Reply with JSON only. Do not think out loud."
    }
}
