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
import kotlinx.coroutines.sync.withLock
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

    // Geegee keeps what the phone's model read of its system prompt between starts (PhoneStart): the
    // first answer after opening the app waited about 25 s for that reading.
    private val phoneEngine = LlamaEngine(startDir = if (Geegee.ON) File(appContext.cacheDir, "phone-model") else null)
    private val onPhoneClient by lazy {
        OnPhoneClient(phoneEngine, phoneModels, system = { withoutLaptop(mindLayer.system(it)) }, warmSystem = { withoutLaptop(mindLayer.system(it, takeDue = false)) })
    }

    /** True while the conductor has a laptop to hand work to: hand-off is on and a link is saved. */
    val laptopLinked: Boolean get() = handoffOn && laptopLinks.get() != null

    /**
     * With the conductor on and no laptop linked, the model must not promise one: the persona's line
     * about laptop jobs is taken out of its first system message (app.geeg.dot.DotPrompt.alone).
     */
    private fun withoutLaptop(system: List<String>): List<String> =
        if (!conductorOn || laptopLinked || system.isEmpty()) system else listOf(app.geeg.dot.DotPrompt.alone(system.first())) + system.drop(1)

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
        // The Geegee build starts with the conductor and what it leans on switched on.
        if (Geegee.ON) app.geeg.assist.AssistSettings.GEEGEE else app.geeg.assist.AssistSettings(),
    )

    @Volatile private var memorySyncOn = false
    @Volatile private var smartConversationOn = false

    /** Mirrors the "Conductor" switch (app.geeg.dot); on from the first start in the Geegee build. */
    @Volatile private var conductorOn = Geegee.ON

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
            // The link to cfg's Claude plan on the laptop (tools/geegee-claude-link.ps1): saved like a key, then the file goes.
            if (brainSetup.importHomeLink()) cloudBrain.forget(app.geeg.agent.BrainProvider.PLAN)
            // Where it is linked, the link follows the laptop when the router has moved it (asked over whichever way still works).
            runCatching {
                cloudBrain.homeStatus(app.geeg.agent.BrainProvider.PLAN)?.let { brainSetup.moveHome(app.geeg.agent.BrainProvider.PLAN, it.addresses) }
            }
            // Facts left for this app at install (tools/geegee-install.ps1 -Remember): kept once, then the file goes.
            File(appContext.filesDir, "remember.txt").takeIf { it.isFile }?.let { file ->
                runCatching { app.geeg.agent.RememberFile.apply(file.readText(), memory, System.currentTimeMillis()) }
                file.delete()
            }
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
            // Laptop jobs that were still out when the app last closed are watched again, and each
            // job that comes back is told to cfg (in the call, or as a line and a notification).
            launch { conductor.finished.collect { job -> runCatching { jobBack(job) } } }
            // A phone job that stops to ask (a tap that pays): said in the call, else a notification; the card answers it too.
            launch {
                conductor.asking.collect { job ->
                    val question = job.ask ?: return@collect
                    runCatching { if (callAnnouncer?.invoke(question, question) != true && !inFront) app.geeg.dot.DotNotice.post(appContext, job, question) }
                }
            }
            conductor.resume()
            assistSettings.settings.collect {
                handoffOn = it.laptopHandoff
                // Geegee never syncs memory: the Geeg app on this phone is the master, and a second
                // app posting a second copy to the laptop would overwrite it.
                memorySyncOn = it.memorySync && !Geegee.ON
                smartConversationOn = it.smartConversation
                conductorOn = it.conductor
            }
        }
    }

    /** GETs from the linked laptop app over the route that works (Wi-Fi address, then USB). Null when none answers. */
    private fun getFromLaptop(path: String, readTimeoutMs: Int): app.geeg.mind.MemorySync.Reply? {
        val link = handoff.active() ?: return null
        for (url in handoff.routes(link)) {
            if (url != app.geeg.laptop.Handoff.USB_URL && !homeNetwork.onWifi()) continue
            try {
                val c = java.net.URL(url + path).openConnection() as java.net.HttpURLConnection
                try {
                    c.requestMethod = "GET"
                    c.connectTimeout = 3_000
                    c.readTimeout = readTimeoutMs
                    c.setRequestProperty("Authorization", "Bearer ${link.token.value}")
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

    // ---------- the agent (app.geeg.agent): a cloud brain, the web, and larger jobs done on the phone ----------

    /** The cloud brain's switch, keys and cfg's pick, for its pages in Geegee's menu. */
    val brainSetup by lazy { app.geeg.agent.BrainSetup(apiKeyStore, assistSettings, appContext, keylessAtFirst = Geegee.ON) }

    private val agentMedia by lazy { app.geeg.agent.AndroidMediaApps(appContext) }

    /** People cfg knows, for the screen that keeps personal things on the phone: his contacts and the people in memory. */
    private var peopleAt = 0L
    private var people: Set<String> = emptySet()
    @Synchronized
    private fun peopleNames(): Set<String> {
        val now = android.os.SystemClock.elapsedRealtime()
        if (peopleAt == 0L || now - peopleAt > 5 * 60_000) {
            val contacts = runCatching { app.geeg.tools.AndroidPhone(appContext).contacts().map { it.name } }.getOrDefault(emptyList())
            val remembered = runCatching { memory.list(app.geeg.mind.MemoryCategory.PERSON, limit = 200).map { it.text.substringBefore(':').substringBefore(" is ").trim() } }.getOrDefault(emptyList())
            people = (contacts + remembered).map { it.trim() }.filter { it.length in 3..40 }.toSet()
            peopleAt = now
        }
        return people
    }

    private val privateScreen by lazy { app.geeg.agent.Private(names = ::peopleNames) }

    /** Model services on the internet, asked for larger jobs while "Cloud brain" is on. */
    val cloudBrain by lazy {
        app.geeg.agent.CloudBrain(
            key = { brainSetup.key(it) },
            http = app.geeg.agent.OkBrainHttp(),
            on = { brainSetup.on() },
            keyless = { brainSetup.keyless() },
            private = privateScreen,
            note = { line -> app.geeg.call.CallLog.info(line) },
            choice = { brainSetup.choice() },
            home = app.geeg.agent.OkHomeHttp(),
        )
    }

    /** "Next brain", "use Gemini as your brain": cfg's pick, changed by saying so. */
    private val brainSwitch by lazy {
        app.geeg.agent.BrainSwitch(
            usable = { cloudBrain.usable(it) },
            current = { brainSetup.choice() },
            pick = { provider, model ->
                brainSetup.setChoice(provider)
                if (provider != null && model != null) brainSetup.setModel(provider, model)
            },
            on = { brainSetup.on() },
        )
    }

    private val agentApps by lazy { app.geeg.tools.AndroidApps(appContext) { app.geeg.agent.MusicPick.pick(agentMedia.players(), app.geeg.agent.PrefsMusicChoice(appContext).get()) } }

    private val phoneWork by lazy {
        app.geeg.agent.AgentWork(
            brain = cloudBrain,
            researcher = app.geeg.agent.Researcher(
                brain = cloudBrain,
                web = app.geeg.agent.AndroidWeb(app.geeg.agent.OkPageHttp()),
                recall = { task -> kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { memory.search(task, limit = 4).map { it.text } } },
                private = privateScreen,
            ),
            view = app.geeg.tools.AndroidScreenView(appContext),
            sight = { brainSetup.sight() },
            apps = { agentApps.installed() },
            appFor = { kind -> agentApps.defaultFor(kind.name) },
            own = setOf(appContext.packageName),
        )
    }

    /** The laptop's jobs as the phone remembers them (the conductor, app.geeg.dot). */
    val dotJobs = app.geeg.dot.DotJobStore(File(appContext.filesDir, "dot_jobs.json"))

    /** What cfg taught about which requests go to the laptop. */
    val dotLearned = app.geeg.dot.DelegationMemory(File(appContext.filesDir, "dot_delegation.tsv"))

    private val dotScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.Default)

    /** Starts the laptop on work, watches it and reports back. Does nothing until the conductor is asked. */
    val conductor = app.geeg.dot.DotConductor(
        laptop = app.geeg.dot.LaptopJobs(
            post = { path, body ->
                kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { postToLaptop(path, body)?.let { it.code to it.body } }
            },
            get = { path, timeoutMs ->
                kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { getFromLaptop(path, timeoutMs)?.let { it.code to it.body } }
            },
        ),
        store = dotJobs,
        scope = dotScope,
        linked = { laptopLinked },
        learned = dotLearned,
        // The agent switch: with no laptop linked, larger jobs are done on the phone itself (app.geeg.agent).
        phone = object : app.geeg.dot.PhoneWork {
            override suspend fun ready(): Boolean = assistSettings.get().agent && phoneWork.ready()
            override suspend fun takes(said: String): Boolean = phoneWork.takes(said)
            override suspend fun run(task: String, progress: (String) -> Unit, ask: suspend (String) -> Boolean) = phoneWork.run(task, progress, ask)
        },
        open = { url -> agentMedia.view(url, null) },
        // Only with the agent switch on; without it "which model are you using" is the phone model's to answer.
        brains = object : app.geeg.dot.BrainSwap {
            private suspend fun mine() = brainSwitch.takeIf { assistSettings.get().agent }
            override suspend fun next() = mine()?.next()
            override suspend fun nextModel() = mine()?.nextModel()
            override suspend fun use(name: String) = mine()?.use(name)
            override suspend fun which() = mine()?.which()
        },
    )

    /** True while the conductor switch is on: the app opens on the conductor's screen. */
    val conductorIsOn: Boolean get() = conductorOn

    /** Set by a running call: says the first text in it and keeps the second as the line. False when it could not. */
    @Volatile var callAnnouncer: ((spoken: String, kept: String) -> Boolean)? = null

    /** True while the app's screen is in front (MainActivity keeps it), so a result that arrives is seen. */
    @Volatile var inFront = false

    /**
     * A laptop job came back. In a call it is said, short; otherwise it becomes Geegee's own line in
     * the conversation and, when the app is not in front, a notification. The line links to the job
     * (geeg://job/<id>), so the screen can put the whole result under it.
     */
    private fun jobBack(job: app.geeg.dot.DotJob) {
        val spoken = app.geeg.dot.Conductor.done(job)
        val kept = "$spoken\n[Open the result](geeg://job/${job.id})"
        if (callAnnouncer?.invoke(spoken, kept) == true) {
            conductor.told(job.id, aloud = true)
            return
        }
        conversation.add(app.geeg.providers.ChatMessage(app.geeg.providers.ChatMessage.Role.ASSISTANT, kept), app.geeg.conversation.Channel.TASK)
        if (inFront) conductor.told(job.id) else app.geeg.dot.DotNotice.post(appContext, job, spoken)
    }

    /**
     * What the conductor makes of a turn before any model is asked: its own answers (status, cancel,
     * results, a yes or no), then memory and projects, then the phone's instant tools, then a hand-off
     * to the laptop. [onScreen] picks the tools' written answer over the spoken one.
     */
    suspend fun dotTurn(history: List<app.geeg.providers.ChatMessage>, onScreen: Boolean): app.geeg.dot.Turn {
        val said = history.lastOrNull()?.takeIf { it.role == app.geeg.providers.ChatMessage.Role.USER }?.text ?: return app.geeg.dot.Turn.Pass
        // A tool that asked "shall I?" gets the next yes or no, not the conductor.
        if (!phoneTools.runner.waitingForYes) {
            val previous = history.dropLast(1).lastOrNull { it.role == app.geeg.providers.ChatMessage.Role.USER }?.text
            val own = conductor.command(said, previous)
            if (own !is app.geeg.dot.Turn.Pass) return own
        }
        mindLayer.answer(history)?.let { return app.geeg.dot.Turn.Said(it) }
        (if (onScreen) phoneTools.shown(said) else phoneTools.spoken(said))?.let { return app.geeg.dot.Turn.Said(mindLayer.withDue(it)) }
        return conductor.delegate(said)
    }

    private val phoneCallBrain = PhoneCallBrain(
        phoneEngine, phoneModels, settingsStore, router,
        system = { history ->
            if (!conductorOn) {
                mindLayer.system(history, app.geeg.call.CALL_RULES)
            } else {
                // One fixed system message for the whole call, notes included: read once while the greeting
                // plays, instead of a few hundred tokens of notes before every answer (see CallNotes).
                // Under a lock: the warm-up and the first reading ahead may both ask, and two sets of
                // notes would mean two different prompts.
                callNotesLock.withLock {
                    callNotes.current() ?: callNotes.keep(
                        withoutLaptop(
                            mindLayer.system(
                                conversation.current.value.map { it.message }.takeLast(app.geeg.dot.CallWindow.MAX),
                                app.geeg.dot.DotPrompt.call(laptopLinked),
                                takeDue = false,
                            ),
                        ),
                    )
                }
            }
        },
        lookingFurther = { mindLayer.lookingFurther },
        // With the conductor on the call's window keeps its start still and needs room to grow (CallWindow).
        maxTurns = { if (conductorOn) app.geeg.dot.CallWindow.MAX else 10 },
        direct = { history ->
            // With the conductor on, memory and the tools were already asked in dotTurn.
            if (conductorOn) null
            else mindLayer.answer(history)
                ?: history.lastOrNull()?.takeIf { it.role == app.geeg.providers.ChatMessage.Role.USER }
                    ?.let { phoneTools.spoken(it.text) }
                    ?.let { mindLayer.withDue(it) }
        },
    )

    private val callNotes = app.geeg.dot.CallNotes()
    private val callNotesLock = kotlinx.coroutines.sync.Mutex()
    @Volatile private var callWindow = app.geeg.dot.CallWindow()

    /** A call is starting: with the conductor on, its prompt gets fresh notes and a window that starts anew. */
    fun callBegins() {
        callNotes.newCall()
        callWindow = app.geeg.dot.CallWindow()
    }

    /** The call's brain. With the conductor off every turn passes straight to the phone's model, as before. */
    val callBrain: app.geeg.call.CallBrain = app.geeg.dot.DotCallBrain(
        phoneCallBrain,
        window = { history -> if (conductorOn) callWindow.of(history) else history },
        // Between turns the phone's model reads the call so far, so its next answer starts sooner.
        readsAhead = { conductorOn },
    ) { history ->
        if (conductorOn) dotTurn(history, onScreen = false) else app.geeg.dot.Turn.Pass
    }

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

    /**
     * The typed thread's way in while the conductor is on: the conductor first ([dotTurn]); a turn
     * it passes goes on to the tools' model pick and the router like any chat message.
     */
    suspend fun dotSend(conversation: List<app.geeg.providers.ChatMessage>, pick: Provider?): app.geeg.router.RouteResult {
        if (!conductorOn || pick != null && pick != Provider.ON_PHONE) return chatSend(conversation, pick)
        fun own(text: String) = app.geeg.router.RouteResult.Answered(text, Provider.ON_PHONE, "Geegee (on phone)", emptyList())
        return when (val turn = runCatching { dotTurn(conversation, onScreen = true) }.getOrElse { if (it is kotlinx.coroutines.CancellationException) throw it else app.geeg.dot.Turn.Pass }) {
            is app.geeg.dot.Turn.Said -> own(turn.text)
            // No laptop to hand it to: the phone's model gets the job with the order to do it now.
            is app.geeg.dot.Turn.Own -> chatSend(app.geeg.dot.DotCallBrain.doNow(conversation, turn.task), pick, memoryAsked = true)
            is app.geeg.dot.Turn.Lead -> {
                kotlin.coroutines.coroutineContext[app.geeg.providers.AnswerStream]?.onText(turn.text + "\n\n")
                val asked = turn.doNow?.let { app.geeg.dot.DotCallBrain.doNow(conversation, it) } ?: conversation
                when (val result = chatSend(asked, pick, memoryAsked = true)) {
                    is app.geeg.router.RouteResult.Answered -> result.copy(text = turn.text + "\n\n" + result.text)
                    else -> own(turn.text)
                }
            }
            app.geeg.dot.Turn.Pass -> chatSend(conversation, pick, memoryAsked = true)
        }
    }

    /**
     * The chat's way in: project requests first (when switched on), then the tools, then the router.
     * [memoryAsked]: the conductor already put the turn to memory and projects, so they are not asked twice.
     */
    suspend fun chatSend(conversation: List<app.geeg.providers.ChatMessage>, pick: Provider?, memoryAsked: Boolean = false): app.geeg.router.RouteResult {
        if (!memoryAsked && (pick == null || pick == Provider.ON_PHONE)) {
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
