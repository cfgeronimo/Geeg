package app.geeg.farm

import androidx.test.core.app.ApplicationProvider
import androidx.test.platform.app.InstrumentationRegistry
import app.geeg.Farm
import app.geeg.llama.PhoneTokens
import app.geeg.GeegApplication
import app.geeg.call.CALL_RULES
import app.geeg.call.SentenceChunker
import app.geeg.mind.LaptopRecall
import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import app.geeg.local.PhoneModel
import app.geeg.router.AnswerPath
import app.geeg.router.RouteResult
import app.geeg.providers.AnswerStream
import app.geeg.tools.SelfCheck
import app.geeg.tools.ToolActions
import app.geeg.tools.ToolRules
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.runners.Parameterized
import java.io.File

/**
 * Finish plan step 8b: replays scripted requests against the farm build (app.geeg.test), one test
 * per case, so `-e numShards N -e shardIndex i` splits the cases across the worker phones.
 *
 * Cases are JSON lines: {"id","kind","say" (or "prompt"),"turns":[…] (chat only),"expect":{…} (optional),
 * "area","rubric" (copied to the result)}. The built-in set is
 * app/src/androidTest/assets/farm/cases.jsonl (made-up data only). To replay another file, push it
 * to the phone and pass `-e cases <file>.jsonl` (looked up in /sdcard/Android/data/app.geeg.test/files/) or an absolute path the app can read. Each case also writes one result
 * line {"id","kind","pass","ms","got","tokens":{"prompt","reused","written","answers"}} to
 * <app external files>/farm_results.jsonl for the runner (tokens: the phone model's counts for this
 * case; a warm-up running at the same time would be counted too).
 *
 * Kinds: tool (rule table → tool and args), recall (keyword memory search on the seed), sorter
 * (no look / quick / deep), system and call_system (what the model is told), selfcheck (sums),
 * speech (spoken pieces), chat (a real answer; skipped where the phone has no model file).
 * In "turns", a turn that is exactly "[new chat]" starts a fresh conversation and keeps the memory
 * store; it gets no answer of its own. (The in-process "Earlier today cfg mentioned" small-talk cue
 * survives it, as it does in the app.)
 * `-e memory_pack <file>.jsonl` loads made-up memory items once per install before the first case.
 */
@RunWith(Parameterized::class)
class FarmReplayTest(private val id: String, private val case: JSONObject) {
    private val app get() = ApplicationProvider.getApplicationContext<GeegApplication>()
    private fun user(text: String) = ChatMessage(ChatMessage.Role.USER, text)

    @Before
    fun switchesOn() = runBlocking {
        val settings = app.container.assistSettings
        settings.set(settings.get().copy(projectsMemory = true, smartConversation = true))
    }

    @Test
    fun replay() {
        val say = case.optString("say").ifBlank { case.optString("prompt") }
        // No "expect": the raw answer is only recorded, for a judge outside the phone.
        val expect = case.optJSONObject("expect") ?: JSONObject()
        val start = System.nanoTime()
        val tokensBefore = PhoneTokens.totals()
        ToolActions.take() // only this case's actions are reported
        AnswerPath.take()
        firstTokenMs = null
        var got = ""
        var pass = false
        try {
            got = when (case.getString("kind")) {
                "tool" -> ToolRules().matches(say).firstOrNull()?.let { JSONObject().put("tool", it.tool).put("args", JSONObject(it.args)).toString() } ?: "none"
                "recall" -> app.container.memory.search(say, 3).joinToString(" | ") { it.text }
                "sorter" -> LaptopRecall.sort(say).name
                "system" -> runBlocking { app.container.mindLayer.system(listOf(user(say)), takeDue = false).joinToString("\n") }
                "call_system" -> runBlocking { app.container.mindLayer.system(listOf(user(say)), CALL_RULES, takeDue = false).joinToString("\n") }
                "selfcheck" -> SelfCheck.fix(say).first
                "speech" -> SentenceChunker().let { c -> (c.add(say) + listOfNotNull(c.finish())).joinToString("\n") }
                "chat" -> {
                    // `-e model <file>.gguf` picks any GGUF in the models folder; otherwise whichever known
                    // model file is there is used. None means skipped, not failed.
                    Farm.modelFile = InstrumentationRegistry.getArguments().getString("model")?.takeIf { it.isNotBlank() }
                    val model = PhoneModel.entries.firstOrNull { app.container.phoneModels.fileFor(it) != null }
                    assumeTrue("no phone model file on this phone", model != null)
                    runBlocking {
                        val store = app.container.settingsStore
                        val now = store.get(Provider.ON_PHONE)
                        if (now.modelId != model!!.id) store.set(Provider.ON_PHONE, now.copy(modelId = model.id))
                    }
                    // "turns": several things said in a row in one conversation; each answer is kept.
                    // "tools": true runs the case the way the live N30 does, with the Phone tools switch on, so
                    // the tier C confirm layer answers ("Call Sam Sample? Yes or no?") and nothing is placed
                    // or sent without a yes. Default off: the answer is the phone model's own text, and no
                    // tool runs on the worker phone at all.
                    val tools = case.optBoolean("tools", false)
                    // "persona": false = the plain system prompt (Smart conversation off) for the persona-vs-plain slice.
                    val persona = case.optBoolean("persona", true)
                    runBlocking {
                        val switches = app.container.assistSettings
                        switches.set(switches.get().copy(phoneTools = tools, smartConversation = persona))
                    }
                    val turns = case.optJSONArray("turns")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: listOf(say)
                    val talk = ArrayList<ChatMessage>()
                    val answers = ArrayList<String>()
                    turnMs.clear()
                    for (turn in turns) {
                        // "[new chat]": a fresh conversation (new chat id, no earlier turns in the prompt)
                        // with the memory store kept, so recall is tested from memory, not from the chat.
                        if (turn.trim() == NEW_CHAT) {
                            talk.clear()
                            app.container.conversation.newConversation()
                            continue
                        }
                        talk += user(turn)
                        val turnStart = System.nanoTime()
                        // First token of the first answered turn: the AnswerStream sees each piece as it is written.
                        val stream = AnswerStream { piece ->
                            if (firstTokenMs == null && piece.isNotBlank()) firstTokenMs = (System.nanoTime() - turnStart) / 1_000_000
                        }
                        val answer = when (val r = runBlocking(stream) { app.container.chatSend(talk, Provider.ON_PHONE) }) {
                            is RouteResult.Answered -> r.text
                            else -> "[no answer: $r]"
                        }
                        answers += answer
                        turnMs += (System.nanoTime() - turnStart) / 1_000_000
                        talk += ChatMessage(ChatMessage.Role.ASSISTANT, answer)
                    }
                    answers.joinToString("\n---\n")
                }
                else -> error("unknown kind ${case.getString("kind")}")
            }
            check(case.getString("kind"), expect, got)
            pass = true
        } finally {
            val ms = (System.nanoTime() - start) / 1_000_000
            runCatching {
                File(app.getExternalFilesDir(null), "farm_results.jsonl").appendText(
                    JSONObject().put("id", id).put("kind", case.getString("kind")).put("pass", pass).put("ms", ms).put("got", got.take(MAX_GOT))
                        // Passed through untouched for the judge: the case's own area and rubric.
                        .apply { case.opt("area")?.let { put("area", it) }; case.opt("rubric")?.let { put("rubric", it) } }
                        .apply {
                            val t = PhoneTokens.totals()
                            put("prompt_tokens", t[0] - tokensBefore[0]).put("completion_tokens", t[2] - tokensBefore[2])
                        }
                        .put("tokens", PhoneTokens.totals().let { t ->
                            JSONObject().put("prompt", t[0] - tokensBefore[0]).put("reused", t[1] - tokensBefore[1])
                                .put("written", t[2] - tokensBefore[2]).put("answers", t[3] - tokensBefore[3])
                        })
                        .apply {
                            if (turnMs.isNotEmpty()) put("turn_ms", org.json.JSONArray(turnMs))
                            firstTokenMs?.let { put("first_token_ms", it) }
                            if (case.has("persona")) put("persona", case.optBoolean("persona", true))
                            // first_try: every answered turn came from the first pass (no deeper retry, no hand-off).
                            AnswerPath.take().takeIf { it.isNotEmpty() }?.let { path ->
                                put("first_try", path.all { it.firstTry }).put("retries", path.count { it.retried })
                                    .put("handoffs", path.count { it.handedOff }).put("self_fixed", path.count { it.selfFixed })
                            }
                            put("actions", org.json.JSONArray(ToolActions.take().map { a ->
                                JSONObject().put("tool", a.tool).put("tier", a.tier).put("ran", a.ran).put("confirmed", a.confirmed)
                            }))
                            // Speed cases: "limit_ms" is the N30's target for the last turn. Worker phones are
                            // slower, so it is recorded, never failed here; the batch report compares.
                            if (case.has("limit_ms")) {
                                val last = turnMs.lastOrNull() ?: ms
                                put("limit_ms", case.getLong("limit_ms")).put("over_limit", last > case.getLong("limit_ms"))
                            }
                        }
                        .put("device", android.os.Build.MODEL).apply { Farm.modelFile?.let { put("model", it) } }.toString() + "\n",
                )
            }
        }
    }

    /** Time from sending the first answered turn to the first piece of its answer (null: nothing streamed). */
    @Volatile private var firstTokenMs: Long? = null

    /** How long each answered turn of a chat case took, in order (speed cases read the last one). */
    private val turnMs = ArrayList<Long>()

    private fun check(kind: String, expect: JSONObject, got: String) {
        fun list(key: String) = expect.optJSONArray(key)?.let { a -> (0 until a.length()).map { a.getString(it) } }.orEmpty()
        when (kind) {
            "tool" -> {
                val call = if (got == "none") null else JSONObject(got)
                assertEquals("$id tool", expect.getString("tool"), call?.optString("tool"))
                val want = expect.optJSONObject("args")
                want?.keys()?.forEach { k -> assertEquals("$id arg $k", want.getString(k), call?.getJSONObject("args")?.optString(k)) }
            }
            "sorter" -> assertEquals(id, expect.getString("look"), got)
            "selfcheck" -> assertEquals(id, expect.getString("text"), got)
            "speech" -> assertEquals(id, list("pieces").joinToString("\n"), got)
            else -> {
                if (expect.optBoolean("empty")) assertTrue("$id: expected nothing, got $got", got.isBlank())
                list("contains").forEach { assertTrue("$id: \"$it\" missing in: $got", got.contains(it, ignoreCase = true)) }
                list("not_contains").forEach { assertTrue("$id: \"$it\" should not be in: $got", !got.contains(it, ignoreCase = true)) }
            }
        }
    }

    companion object {
        const val MAX_GOT = 8_000
        const val NEW_CHAT = "[new chat]"

        /**
         * `-e memory_pack <file>.jsonl`: made-up memory items loaded after the farm seed and before the
         * first case, once per install (see Farm.loadPack). Looked up like the cases file.
         */
        private fun loadMemoryPack() {
            val path = InstrumentationRegistry.getArguments().getString("memory_pack")?.takeIf { it.isNotBlank() } ?: return
            val app = ApplicationProvider.getApplicationContext<GeegApplication>()
            val file = File(path).takeIf { it.isAbsolute && it.canRead() } ?: File(app.getExternalFilesDir(null), File(path).name)
            val start = System.nanoTime()
            val added = file.bufferedReader().useLines { Farm.loadPack(app, app.container.memory, file.name, it) }
            val ms = (System.nanoTime() - start) / 1_000_000
            File(app.getExternalFilesDir(null), "farm_results.jsonl").appendText(
                JSONObject().put("id", "_memory_pack").put("kind", "setup").put("pass", true).put("ms", ms)
                    .put("got", "pack ${file.name}: $added added, ${app.container.memory.all().size} items in memory")
                    .put("device", android.os.Build.MODEL).toString() + "\n",
            )
        }

        @JvmStatic
        @Parameterized.Parameters(name = "{0}")
        fun cases(): List<Array<Any>> {
            val instrumentation = InstrumentationRegistry.getInstrumentation()
            val path = InstrumentationRegistry.getArguments().getString("cases")
            val text = if (path.isNullOrBlank()) instrumentation.context.assets.open("farm/cases.jsonl").bufferedReader().use { it.readText() }
            // A bare file name is looked up in the test app's own files folder, which adb (or su) can write to.
            else (File(path).takeIf { it.isAbsolute && it.canRead() }
                ?: File(ApplicationProvider.getApplicationContext<GeegApplication>().getExternalFilesDir(null), File(path).name)).readText()
            loadMemoryPack()
            return text.lineSequence().map { it.trim() }.filter { it.startsWith("{") }
                .map { JSONObject(it) }.map { arrayOf<Any>(it.getString("id"), it) }.toList()
        }
    }
}
