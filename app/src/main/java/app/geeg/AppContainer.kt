package app.geeg

import android.content.Context
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.preferencesDataStoreFile
import app.geeg.call.CallModels
import app.geeg.call.PhoneCallBrain
import app.geeg.commands.CommandingRouter
import app.geeg.commands.HubCommandRunner
import app.geeg.keys.ApiKeyStore
import app.geeg.keys.KeystoreCipher
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.collectLatest
import app.geeg.keys.SecretCipher
import app.geeg.providers.ChatGptClient
import app.geeg.providers.ClaudeClient
import app.geeg.local.AppPhoneModelFiles
import app.geeg.local.LlamaEngine
import app.geeg.local.PhoneModelFiles
import app.geeg.local.WifiHomeNetwork
import app.geeg.providers.DeepSeekClient
import app.geeg.providers.LaptopClient
import app.geeg.providers.OnPhoneClient
import app.geeg.providers.Provider
import app.geeg.router.GuardedSpend
import app.geeg.router.ModelRouter
import app.geeg.router.RoutePolicy
import app.geeg.router.StoredKeys
import app.geeg.router.StoredModels
import app.geeg.settings.SettingsStore
import app.geeg.spend.SpendGuard
import app.geeg.spend.SpendStore
import java.io.File
import java.time.Clock

/** The app's long-lived objects, built once by hand. [cipher] is replaceable for JVM tests. */
class AppContainer(context: Context, cipher: SecretCipher = KeystoreCipher()) {

    val appContext: Context = context.applicationContext

    val apiKeyStore = ApiKeyStore(appContext, cipher)

    val settingsStore = SettingsStore(
        PreferenceDataStoreFactory.create { appContext.preferencesDataStoreFile("geeg_settings") },
    )

    val spendStore = SpendStore(
        PreferenceDataStoreFactory.create { appContext.preferencesDataStoreFile("geeg_spend") },
        Clock.systemDefaultZone(),
    )

    // Created by the app at start, so it owns the folder before any adb copy into it.
    val phoneModels: PhoneModelFiles = AppPhoneModelFiles(File(appContext.getExternalFilesDir(null), "models"), override = { if (Farm.ON) Farm.modelFile else null })
        .also { it.folder }

    private val homeNetwork = WifiHomeNetwork(appContext)

    private val keys = StoredKeys(apiKeyStore)

    /** Runs Geeg's fixed commands through the laptop hub. */
    private val hubRunner = HubCommandRunner(homeNetwork, token = { keys.keyFor(Provider.LAPTOP) })

    /** Media and home commands on the Geeg Laptop app (when hand-off is on and linked). */
    val laptopCommands = app.geeg.laptop.LaptopCommands { body ->
        kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            postToLaptop("/commands", body, app.geeg.laptop.LaptopCommands.READ_TIMEOUT_MS)?.let { it.code to it.body }
        }
    }

    /** Fixed commands: the laptop app when linked, otherwise the old hub. */
    val commandRunner = app.geeg.commands.CommandRunner { command -> laptopCommands.named(command) ?: hubRunner.run(command) }

    private val phoneEngine = LlamaEngine()
    private val onPhoneClient by lazy { OnPhoneClient(phoneEngine, phoneModels, system = { mindLayer.system(it) }, warmSystem = { mindLayer.system(it, takeDue = false) }) }

    /** The Geeg Laptop app's URL and phone token (encrypted). Read from files/laptop_link.json once. */
    val laptopLinks = app.geeg.laptop.LaptopLinkStore(
        appContext.getSharedPreferences("geeg_laptop_link", Context.MODE_PRIVATE),
        cipher,
    )

    /** Mirrors the "Laptop hand-off" switch so routing can read it on every message. */
    @Volatile private var handoffOn = false

    /** "When I'm home" means the Wi-Fi the laptop app lives on, not any Wi-Fi (finish plan step 1c). */
    private val homePlace by lazy {
        val prefs = appContext.getSharedPreferences("geeg_home", Context.MODE_PRIVATE)
        app.geeg.local.HomePlace(
            onWifi = { homeNetwork.onWifi() },
            wifiName = { homeNetwork.ssid() },
            savedName = { prefs.getString("wifi_name", null) },
            saveName = { prefs.edit().putString("wifi_name", it).apply() },
            laptopOnWifi = { handoff.state.value == app.geeg.laptop.LinkState.WIFI },
        )
    }

    val handoff = app.geeg.laptop.Handoff(
        on = { handoffOn },
        links = { laptopLinks.get() },
        probe = { url ->
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                app.geeg.laptop.Handoff.httpReachable(url, app.geeg.laptop.Handoff.QUICK_PROBE_MS)
            }
        },
    )

    /** The chat's router: phone only by default; with Laptop hand-off on, harder work goes to the laptop app. */
    val router = CommandingRouter(
        models = ModelRouter(
            clients = mapOf(
                Provider.CLAUDE to ClaudeClient(),
                Provider.CHATGPT to ChatGptClient(),
                Provider.DEEPSEEK to DeepSeekClient(),
                Provider.ON_PHONE to onPhoneClient,
                Provider.LAPTOP to handoff.client(LaptopClient(homeNetwork)) { url ->
                    LaptopClient(homeNetwork, url, allowOffWifi = url.startsWith("http://127.0.0.1"))
                },
            ),
            keys = handoff.keys(keys),
            models = handoff.models(StoredModels(settingsStore)),
            spend = GuardedSpend(SpendGuard(settingsStore, spendStore)),
            policy = RoutePolicy.switching { handoffOn },
        ),
        commands = commandRunner,
    )

    /** On/off switches for the assist helpers and the phone tools (all off by default). */
    val assistSettings = app.geeg.assist.AssistSettingsStore(
        PreferenceDataStoreFactory.create { appContext.preferencesDataStoreFile("geeg_assist") },
    )

    @Volatile private var memorySyncOn = false
    @Volatile private var smartConversationOn = false

    /** The phone side of the memory sync to the laptop app (switch "Share memory with the laptop"). */
    val memorySync by lazy {
        app.geeg.mind.MemorySync(memory, app.geeg.mind.SqliteSyncStore(appContext), post = { body -> postToLaptop("/mind/sync", body) }, notes = plainNotes,
            // A trait suggestion from the laptop's reflection only counts while Smart conversation is on.
            traits = { trait, delta, text, why -> if (smartConversationOn) personality.fromLaptop(trait, delta, text, why) else null },
        )
    }

    /** The laptop's read-only copy of the conversations (step 7.7); rides on the memory sync switch. */
    private val chatSync by lazy { app.geeg.mind.ChatSync(conversation, forgotten) { body -> postToLaptop("/mind/chats", body) } }

    private val laptopRecall = app.geeg.mind.LaptopRecall { body -> postToLaptop("/mind/search", body, app.geeg.mind.LaptopRecall.TIMEOUT_MS.toInt()) }
    private val recallScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.IO)

    /** Asks the laptop's search, giving up after 2 s so a memory question never waits on a slow laptop. */
    private suspend fun recallFromLaptop(question: String): List<app.geeg.mind.LaptopRecall.Hit> {
        val up = handoff.state.value.let { it == app.geeg.laptop.LinkState.WIFI || it == app.geeg.laptop.LinkState.USB }
        if (!handoffOn || !memorySyncOn || !up) return emptyList()
        val asked = recallScope.async { laptopRecall.search(question) }
        // A match that says something cfg had Geeg forget is dropped here too, whatever the laptop still holds.
        return kotlinx.coroutines.withTimeoutOrNull(app.geeg.mind.LaptopRecall.TIMEOUT_MS) { asked.await() }.orEmpty().filterNot { forgotten.covers(it.text) || app.geeg.mind.Secrets.looksSecret(it.text) }
    }

    /** The laptop's testing agent, used from the phone (Settings switch "Test agent"; the key stays on the laptop). */
    val testAgent: app.geeg.testagent.TestAgentClient by lazy {
        app.geeg.testagent.TestAgentClient(
            post = { path, body ->
                kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { postToLaptop(path, body)?.let { it.code to it.body } }
            },
            stream = { path, body, onLine ->
                kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { streamFromLaptop(path, body, onLine) }
            },
        )
    }

    /**
     * POSTs JSON to the linked laptop app and hands each line of the reply to [onLine] as it arrives
     * (the test agent's event stream). The HTTP status, or null when no route answered.
     */
    private fun streamFromLaptop(path: String, body: String, onLine: (String) -> Unit): Int? {
        val link = handoff.active() ?: return null
        for (url in handoff.routes(link)) {
            if (url != app.geeg.laptop.Handoff.USB_URL && !homeNetwork.onWifi()) continue
            val c = try {
                java.net.URL(url + path).openConnection() as java.net.HttpURLConnection
            } catch (e: java.io.IOException) {
                continue
            }
            try {
                c.requestMethod = "POST"
                c.connectTimeout = 3_000
                // An agent turn can think or run a tool for minutes between events.
                c.readTimeout = 300_000
                c.doOutput = true
                c.setRequestProperty("Authorization", "Bearer ${link.token.value}")
                c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                c.setRequestProperty("Accept", "text/event-stream")
                try {
                    c.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
                } catch (e: java.io.IOException) {
                    continue // this route didn't connect: try the next one
                }
                val code = try { c.responseCode } catch (e: java.io.IOException) { continue }
                if (code !in 200..299) {
                    runCatching { c.errorStream?.use { it.readBytes() } }
                    return code
                }
                // From here the laptop has the message: never send it again on another route.
                try {
                    c.inputStream.bufferedReader(Charsets.UTF_8).use { r ->
                        while (true) onLine(r.readLine() ?: break)
                    }
                } catch (e: java.io.IOException) {
                    onLine("")
                    onLine("event: error")
                    onLine("data: {\"message\": \"The link to the laptop dropped during the answer.\"}")
                    onLine("")
                }
                return code
            } finally {
                c.disconnect()
            }
        }
        return null
    }

    /** POSTs JSON to the linked laptop app over the route that works (Wi-Fi address, then USB). Null when none answers. */
    private fun postToLaptop(path: String, body: String, readTimeoutMs: Int = 20_000): app.geeg.mind.MemorySync.Reply? {
        val link = handoff.active() ?: return null
        for (url in handoff.routes(link)) {
            if (url != app.geeg.laptop.Handoff.USB_URL && !homeNetwork.onWifi()) continue
            try {
                val c = java.net.URL(url + path).openConnection() as java.net.HttpURLConnection
                try {
                    c.requestMethod = "POST"
                    c.connectTimeout = 3_000
                    c.readTimeout = readTimeoutMs
                    c.doOutput = true
                    c.setRequestProperty("Authorization", "Bearer ${link.token.value}")
                    c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                    c.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
                    val code = c.responseCode
                    val text = (if (code in 200..299) c.inputStream else c.errorStream)?.use { it.readBytes().toString(Charsets.UTF_8) }.orEmpty()
                    return app.geeg.mind.MemorySync.Reply(code, text)
                } finally {
                    c.disconnect()
                }
            } catch (e: java.io.IOException) {
                continue
            }
        }
        return null
    }

    /** The read-only Diagnostics tab (finish plan step 1b). */
    val diagnostics by lazy {
        app.geeg.diagnostics.Diagnostics(
            model = { kotlinx.coroutines.runBlocking { settingsStore.get(Provider.ON_PHONE).modelId } },
            handoffOn = { handoffOn },
            link = { handoff.state.value },
            linkedTo = { laptopLinks.get()?.url },
            memory = { memory.all() },
            // The laptop's backup script leaves the time here after each verified backup.
            lastBackup = { File(appContext.filesDir, "last_backup.txt").takeIf { it.isFile }?.let { f -> f.readText().trim().toLongOrNull() ?: f.lastModified() } },
            storageBytes = {
                listOfNotNull(appContext.dataDir, appContext.getExternalFilesDir(null))
                    .sumOf { dir -> dir.walkTopDown().filter { it.isFile }.sumOf { it.length() } }
            },
            appRamBytes = { android.os.Debug.getPss() * 1024L },
            freeRamBytes = {
                val info = android.app.ActivityManager.MemoryInfo()
                (appContext.getSystemService(Context.ACTIVITY_SERVICE) as android.app.ActivityManager).getMemoryInfo(info)
                info.availMem
            },
            toolLog = { phoneTools.log.recent(app.geeg.diagnostics.Diagnostics.TOOL_RUNS) },
        )
    }

    /**
     * Imports a laptop link file if one was dropped in, then follows the "Laptop hand-off" switch
     * for as long as the app runs. Started by GeegApplication only, so a test's own container
     * never keeps a DataStore open.
     */
    fun watchLaptopHandoff() {
        kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.IO).launch {
            laptopLinks.importFrom(File(appContext.filesDir, "laptop_link.json"))
            runCatching { app.geeg.mind.Playbook.use(appContext.assets.open(app.geeg.mind.Playbook.ASSET).bufferedReader().use { it.readText() }) }
            app.geeg.laptop.HandoffMeta.extras = { conversation, call -> mindLayer.handoffExtras(conversation, call) }
            launch { handoff.watch({ url -> app.geeg.laptop.Handoff.httpReachable(url) }) }
            launch {
                // Past conversations go to the laptop's read-only copy once a minute, while memory is shared.
                var wasUp = false
                while (true) {
                    val up = handoff.state.value.let { it == app.geeg.laptop.LinkState.WIFI || it == app.geeg.laptop.LinkState.USB }
                    if (up && !wasUp) chatSync.forget()
                    wasUp = up
                    if (up && handoffOn && memorySyncOn && laptopLinks.get() != null && chatSync.due()) runCatching { chatSync.syncOnce() }
                    kotlinx.coroutines.delay(app.geeg.mind.MemorySync.HEARTBEAT_MS)
                }
            }
            launch {
                memorySync.run(
                    enabled = { handoffOn && memorySyncOn && laptopLinks.get() != null },
                    connected = { handoff.state.value.let { it == app.geeg.laptop.LinkState.WIFI || it == app.geeg.laptop.LinkState.USB } },
                )
            }
            launch { warmPhoneModel() }
            assistSettings.settings.collect {
                handoffOn = it.laptopHandoff
                memorySyncOn = it.memorySync
                smartConversationOn = it.smartConversation
            }
        }
    }

    /**
     * When the laptop can't answer, the phone model reads the current chat's start in the background
     * (low priority), so the first answer doesn't spend a minute reading. Any real answer stops it.
     */
    private suspend fun warmPhoneModel(): Unit = kotlinx.coroutines.coroutineScope {
        kotlinx.coroutines.delay(3_000)
        // Again when the laptop comes or goes: what was read is kept, so a repeat costs little.
        handoff.state.collectLatest {
            kotlinx.coroutines.delay(3_000)
            val modelId = settingsStore.get(Provider.ON_PHONE).modelId
            val worth = app.geeg.local.PhoneWarm.worthIt(
                modelOnPhone = phoneModels.fileFor(app.geeg.local.PhoneModel.byId(modelId)) != null,
                inCall = app.geeg.wakeword.WakeWord.callActive.value,
            )
            if (!worth) return@collectLatest
            val messages = conversation.current.value.map { it.message }
            app.geeg.local.PhoneWarm.start(this) {
                val started = System.currentTimeMillis()
                runCatching {
                    kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Default) {
                        onPhoneClient.warm(modelId, messages)
                    }
                }.onSuccess { runCatching { android.util.Log.i("GeegWarm", "phone model warm in ${System.currentTimeMillis() - started} ms") } }
            }
        }
    }

    private val plainNotes by lazy { app.geeg.tools.SqliteNotes(appContext) }

    /** Sorted memory on the phone (MIND_SPEC M3): facts, preferences, people, scripts, docs, events. */
    val memory by lazy {
        // The farm build never loads the starter pack (it has lines about cfg): made-up memory only.
        if (Farm.ON) app.geeg.mind.SqliteMemory(appContext, plainNotes, seed = { emptyList() })
        else app.geeg.mind.SqliteMemory(appContext, plainNotes)
    }

    /** What cfg had Geeg forget, as key-word hashes (H12). */
    val forgotten by lazy { app.geeg.mind.Forgotten(File(appContext.filesDir, "forgotten.txt")) }
    private val filedNotes by lazy { app.geeg.mind.FiledNotes(plainNotes, memory, forgotten) }

    /** The phone tools: tried first for each chat message when switched on; otherwise the router. */
    val phoneTools = app.geeg.tools.PhoneTools(
        context = appContext,
        switches = assistSettings,
        engine = phoneEngine,
        files = phoneModels,
        settings = settingsStore,
        fallback = { conversation, pick -> router.send(conversation, pick) },
        notes = filedNotes,
        onFailed = { request, tool, said -> mindLayer.toolFailed(request, tool, said) },
    ).also { it.runner.media = { said -> laptopCommands.said(said) } }

    /** Speech files for the live voice call. */
    val callModels = CallModels(File(appContext.getExternalFilesDir(null), "call"))

    /** The call answers with the same phone model, streamed. */
    /** The conversation the chat and the voice call share, on the phone only. */
    val conversation = app.geeg.conversation.ConversationStore(java.io.File(appContext.filesDir, "conversation.jsonl"))

    val callBrain = PhoneCallBrain(
        phoneEngine, phoneModels, settingsStore, router,
        system = { mindLayer.system(it, app.geeg.call.CALL_RULES) },
        lookingFurther = { mindLayer.lookingFurther },
        direct = { history ->
            mindLayer.answer(history)
                ?: history.lastOrNull()?.takeIf { it.role == app.geeg.providers.ChatMessage.Role.USER }
                    ?.let { phoneTools.spoken(it.text) }
                    ?.let { mindLayer.withDue(it) }
        },
    )

    /** Projects, their tasks and decisions (SQLite on the phone). */
    val projects by lazy { app.geeg.mind.SqliteProjects(appContext) }

    /** Each project's files: `files/projects/<id>/`. */
    fun projectFolder(id: Long) = File(appContext.filesDir, "projects/$id").apply { mkdirs() }

    /** The personality that grows (step 7.4): one append-only log in files/personality.tsv. */
    val personality by lazy { app.geeg.mind.Personality(app.geeg.mind.Personality.TraitLog.InFile(File(appContext.filesDir, "personality.tsv"))) }

    /** Projects and memory, and Geeg's persona (`app.geeg.mind`); both switches off by default. */
    val mindLayer by lazy {
        app.geeg.mind.MindLayer(
            app.geeg.mind.Mind(projects, plainNotes, memory = memory, files = { id -> projectFolder(id).list()?.sorted().orEmpty() }),
            assistSettings,
            lessons = app.geeg.mind.Lessons(memory),
            memory = memory,
            intentions = app.geeg.mind.Intentions(memory, atHome = { homePlace.atHome() }),
            recall = { question -> recallFromLaptop(question) },
            personality = personality,
        )
    }

    /** The chat's way in: project requests first (when switched on), then the tools, then the router. */
    suspend fun chatSend(conversation: List<app.geeg.providers.ChatMessage>, pick: Provider?): app.geeg.router.RouteResult {
        if (pick == null || pick == Provider.ON_PHONE) {
            app.geeg.providers.step(app.geeg.providers.Steps.MEMORY)
            mindLayer.answer(conversation)?.let {
                app.geeg.router.AnswerPath.record(retried = false, handedOff = false, selfFixed = false)
                return app.geeg.router.RouteResult.Answered(it, Provider.ON_PHONE, "Geeg memory (on phone)", emptyList())
            }
        }
        var result = phoneTools.send(conversation, pick)
        // Geeg said it doesn't know after a quick look at memory: look once more, deeper, before cfg reads that.
        val asked = conversation.lastOrNull()?.takeIf { it.role == app.geeg.providers.ChatMessage.Role.USER }?.text
        val first = result
        var retried = false
        if (asked != null && first is app.geeg.router.RouteResult.Answered && first.provider == Provider.ON_PHONE &&
            mindLayer.deeperWouldHelp(asked, first.text)
        ) {
            kotlin.coroutines.coroutineContext[app.geeg.providers.AnswerStream]?.onText("\n\nLet me look further.\n\n")
            val second = mindLayer.deeper { phoneTools.send(conversation, pick) }
            retried = true
            if (second is app.geeg.router.RouteResult.Answered) result = second
        }
        val answered = result as? app.geeg.router.RouteResult.Answered ?: return result
        // A short self-check: sums the phone model wrote are worked out again by code.
        val checked = if (answered.provider == Provider.ON_PHONE) app.geeg.tools.SelfCheck.fix(answered.text).first else answered.text
        // First-try bookkeeping for test reports: a question the phone was meant to answer (asked of it, or
        // left to the router) that was answered somewhere else was handed off.
        app.geeg.router.AnswerPath.record(
            retried = retried,
            handedOff = (pick == null || pick == Provider.ON_PHONE) && answered.provider != Provider.ON_PHONE,
            selfFixed = checked != answered.text,
        )
        return answered.copy(text = mindLayer.withDue(checked))
    }
}
