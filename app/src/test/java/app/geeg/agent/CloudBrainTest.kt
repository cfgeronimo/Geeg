package app.geeg.agent

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * cfg, Dec 18: "a free alternative that works as well if not better than GPTs", "coding tasks
 * should swap its built in model to the right one", and later the same day "get all the free
 * models with usage limits ... connected and ready to go and I'll just swap through them. I want
 * deepseek in there too". The cloud brain is a chain of model services; left to itself it asks the
 * free ones in the order that suits the work, and cfg's pick goes first.
 */
class CloudBrainTest {

    private data class Sent(val url: String, val key: String?, val model: String, val body: String, val headers: Map<String, String>)

    private val sent = mutableListOf<Sent>()
    private val asked = mutableListOf<String>()
    private var answers: (Sent) -> HttpReply = { ok("fine") }
    private var lists: (String) -> HttpReply = { HttpReply(404, "") }
    private var keys = mutableMapOf(BrainProvider.NVIDIA to "nv-key", BrainProvider.GOOGLE to "g-key")
    private var switchedOn = true
    private var keylessAllowed = false
    private var picked: BrainChoice? = null
    private var clock = 1_000_000L
    private val notes = mutableListOf<String>()

    private fun ok(text: String, finish: String = "stop", model: String? = null) = HttpReply(
        200,
        """{${model?.let { "\"model\":\"$it\"," } ?: ""}"choices":[{"finish_reason":"$finish","message":{"role":"assistant","content":${kotlinx.serialization.json.JsonPrimitive(text)}}}]}""",
    )

    private fun brain() = CloudBrain(
        key = { keys[it] },
        http = { url, headers, body ->
            if (body == null) {
                asked += url
                lists(url)
            } else {
                val model = Regex(""""model":"([^"]+)"""").find(body)!!.groupValues[1]
                Sent(url, headers["Authorization"]?.removePrefix("Bearer "), model, body, headers).also { sent += it }.let(answers)
            }
        },
        on = { switchedOn },
        keyless = { keylessAllowed },
        private = Private(names = { setOf("Dana") }),
        now = { clock },
        note = { notes += it },
        choice = { picked },
    )

    private val ask = listOf(BrainMessage("system", "You are a careful researcher."), BrainMessage("user", "Which budget phone has the most RAM?"))

    @Test
    fun eachKindOfWorkGoesToTheServiceAndTheModelThatSuitIt() = runTest {
        // Hard thinking: the strongest thinker that is set up.
        val reason = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("fine", reason.text)
        assertEquals("gemini-helium", reason.model)
        assertEquals("Google", reason.provider)
        assertEquals("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", sent.last().url)
        assertEquals("g-key", sent.last().key)

        // On one service, code and thinking go to different models (cfg: "coding tasks should swap its built in model to the right one").
        keys.remove(BrainProvider.GOOGLE)
        val code = brain().ask(Purpose.CODE, ask) as BrainReply.Text
        assertEquals("qwen/qwen4-35b-a3b", code.model)
        assertEquals("https://integrate.api.nvidia.com/v1/chat/completions", sent.last().url)
        assertEquals("nv-key", sent.last().key)
        assertEquals("nvidia/nemotron-3-ultra-550b-a55b", (brain().ask(Purpose.REASON, ask) as BrainReply.Text).model)

        // A quick step goes to the fastest service that is set up.
        keys[BrainProvider.GROQ] = "groq-key"
        assertEquals("Groq", (brain().ask(Purpose.QUICK, ask) as BrainReply.Text).provider)
    }

    @Test
    fun aServiceWithoutAKeyIsPassedOver() = runTest {
        keys.remove(BrainProvider.GOOGLE)
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("NVIDIA", reply.provider)
        assertEquals(1, sent.size)
    }

    @Test
    fun aServiceThatIsOutOfItsFreeQuotaIsLeftAloneForAWhile() = runTest {
        answers = { if ("googleapis" in it.url) HttpReply(429, """{"error":{"message":"quota"}}""") else ok("from nvidia") }
        val brain = brain()
        assertEquals("from nvidia", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).text)
        assertEquals("is out of its allowance", brain.health(BrainProvider.GOOGLE)?.words)
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        // Not asked again while it rests.
        assertTrue(sent.none { "googleapis" in it.url })
        clock += CloudBrain.REST_MS + 1
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        assertTrue(sent.first().url.contains("googleapis"))
    }

    @Test
    fun aServiceThatSaysHowLongToWaitIsLeftAloneThatLong() = runTest {
        // A per-minute limit is over in seconds: ten minutes of rest would waste the service.
        answers = { if ("googleapis" in it.url) HttpReply(429, "{}", retryAfterSeconds = 30) else ok("from nvidia") }
        val brain = brain()
        brain.ask(Purpose.REASON, ask)
        clock += 20_000
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        assertTrue(sent.none { "googleapis" in it.url })
        clock += 11_000
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        assertTrue(sent.first().url.contains("googleapis"))
    }

    @Test
    fun aRefusedKeyIsNotTriedAgainUntilItChanges() = runTest {
        answers = { if ("googleapis" in it.url) HttpReply(401, """{"error":"bad key"}""") else ok("from nvidia") }
        val brain = brain()
        brain.ask(Purpose.REASON, ask)
        assertEquals("refused its key", brain.health(BrainProvider.GOOGLE)?.words)
        clock += 24 * 60 * 60 * 1000L
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        assertTrue(sent.none { "googleapis" in it.url })
        // cfg pasted another key.
        brain.forget(BrainProvider.GOOGLE)
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        assertTrue(sent.first().url.contains("googleapis"))
    }

    @Test
    fun aModelTheServiceNoLongerHasGivesWayToItsNextOne() = runTest {
        keys.remove(BrainProvider.GOOGLE)
        val first = BrainProvider.NVIDIA.models.getValue(Purpose.CODE)[0]
        answers = { if (it.model == first) HttpReply(404, """{"error":"no such model"}""") else ok("second model") }
        val reply = brain().ask(Purpose.CODE, ask) as BrainReply.Text
        assertEquals(BrainProvider.NVIDIA.models.getValue(Purpose.CODE)[1], reply.model)
    }

    @Test
    fun aModelThatThoughtItsWholeLimitAwayIsAskedAgainWithRoom() = runTest {
        // N30, Dec 18: a step of a task inside Chrome came back "200 but empty". The free models think first,
        // and that thinking counts against the limit; checked on Kilo's models the same day.
        answers = { if (""""max_tokens":1000""" in it.body) ok("", finish = "length") else ok("""{"action":"tap","index":1}""") }
        val reply = brain().ask(Purpose.REASON, ask, maxTokens = 1_000) as BrainReply.Text
        assertEquals("""{"action":"tap","index":1}""", reply.text)
        assertEquals(2, sent.size)
        assertTrue(sent[1].body, """"max_tokens":6000""" in sent[1].body)
        assertEquals(sent[0].model, sent[1].model)
    }

    @Test
    fun anAnswerThatStoppedInTheMiddleIsAskedForAgainWithRoom() = runTest {
        // N30, Dec 18: a write-up ended "OnePlus phones historically allow bootloader unlocking via O".
        answers = {
            if (""""max_tokens":2400""" in it.body) ok("OnePlus phones historically allow bootloader unlocking via O", finish = "length")
            else ok("OnePlus phones historically allow bootloader unlocking via their own tool.")
        }
        val reply = brain().ask(Purpose.REASON, ask, maxTokens = 2_400) as BrainReply.Text
        assertEquals("OnePlus phones historically allow bootloader unlocking via their own tool.", reply.text)
        assertEquals(2, sent.size)
        assertTrue(""""max_tokens":6000""" in sent[1].body)
        assertTrue(notes.toString(), notes.any { "stopped at its limit of 2400, asking again with 6000" in it })
    }

    @Test
    fun whenAskingAgainFailsWhatThereWasOfTheAnswerIsKept() = runTest {
        answers = {
            if (""""max_tokens":2400""" in it.body) ok("The first half of the answer", finish = "length") else HttpReply(429, "{}")
        }
        val brain = brain()
        assertEquals("The first half of the answer", (brain.ask(Purpose.REASON, ask, maxTokens = 2_400) as BrainReply.Text).text)
        // And one that is still cut with all the room there is, is what there is.
        answers = { ok("Still not finished", finish = "length") }
        assertEquals("Still not finished", (brain().ask(Purpose.REASON, ask, maxTokens = 2_400) as BrainReply.Text).text)
        assertEquals(""""max_tokens":6000""", Regex(""""max_tokens":\d+""").find(sent.last().body)?.value)
    }

    @Test
    fun aVerySmallLimitIsRaisedBeforeItIsEverSent() = runTest {
        brain().ask(Purpose.QUICK, ask, maxTokens = 220)
        assertTrue(sent.last().body, """"max_tokens":800""" in sent.last().body)
    }

    @Test
    fun aSettingAModelRefusesIsLeftOutAndItIsAskedAgain() = runTest {
        answers = {
            if ("temperature" in it.body) HttpReply(400, """{"error":{"message":"Unsupported parameter: 'temperature' is not supported with this model."}}""")
            else ok("without it")
        }
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("without it", reply.text)
        assertEquals(2, sent.size)
        assertEquals(sent[0].model, sent[1].model)
        assertTrue(sent[1].body, """"max_completion_tokens":1200""" in sent[1].body && "max_tokens" !in sent[1].body.replace("max_completion_tokens", ""))
    }

    @Test
    fun whenEveryServiceFailsItSaysSoInsteadOfInventingAnAnswer() = runTest {
        answers = { HttpReply(0, "") }
        val reply = brain().ask(Purpose.REASON, ask)
        assertTrue(reply is BrainReply.Failed && reply.why == BrainReply.Why.UNREACHABLE)
    }

    @Test
    fun nothingPersonalIsEverSent() = runTest {
        val reply = brain().ask(Purpose.REASON, listOf(BrainMessage("user", "what should I get Dana for her birthday")))
        assertTrue(reply is BrainReply.Failed && reply.why == BrainReply.Why.PRIVATE)
        assertTrue(sent.isEmpty())
    }

    @Test
    fun nothingPersonalGoesToAServiceCfgPaysForEither() = runTest {
        keys[BrainProvider.CLAUDE] = "sk-ant-test"
        picked = BrainChoice(BrainProvider.CLAUDE)
        val reply = brain().ask(Purpose.REASON, listOf(BrainMessage("user", "what should I get Dana for her birthday")))
        assertTrue(reply is BrainReply.Failed && reply.why == BrainReply.Why.PRIVATE)
        assertTrue(sent.isEmpty())
    }

    @Test
    fun whatWasReadOnTheWebIsNotTakenForCfgsOwn() = runTest {
        // A shop's page has its phone number and mailbox on it: public text, read for the job.
        val page = BrainMessage("user", "Sources:\n[1] Call 415-555-0137 or write to sales@example.com. Dana says: great phone.", fromWeb = true)
        val reply = brain().ask(Purpose.REASON, ask + page)
        assertTrue(reply.toString(), reply is BrainReply.Text)
        // One user message goes out: the task, then what was read.
        assertTrue(sent.last().body.contains("Which budget phone has the most RAM?\\n\\nSources:"))
        // cfg's own words beside it are screened as ever.
        sent.clear()
        val own = brain().ask(Purpose.REASON, listOf(BrainMessage("user", "what should I get Dana for her birthday"), page))
        assertTrue(own is BrainReply.Failed && own.why == BrainReply.Why.PRIVATE)
        assertTrue(sent.isEmpty())
    }

    @Test
    fun theAppsOwnInstructionsAreNotWhatIsScreened() = runTest {
        // N30, Dec 18: the screen agent's rules say "never enter a password", and that word held every step back.
        val rules = BrainMessage("system", "Never enter a password or payment details.")
        assertTrue(brain().ask(Purpose.REASON, listOf(rules, BrainMessage("user", "Goal: search for cheap phones"))) is BrainReply.Text)
        // What cfg said is still screened.
        val own = brain().ask(Purpose.REASON, listOf(rules, BrainMessage("user", "Goal: type my password hunter2")))
        assertTrue(own is BrainReply.Failed && own.why == BrainReply.Why.PRIVATE)
    }

    @Test
    fun switchedOffNothingIsSent() = runTest {
        switchedOn = false
        val brain = brain()
        assertFalse(brain.ready())
        val reply = brain.ask(Purpose.REASON, ask)
        assertTrue(reply is BrainReply.Failed && reply.why == BrainReply.Why.OFF)
        assertTrue(sent.isEmpty())
    }

    @Test
    fun theServicesThatNeedNoAccountAreOnlyUsedWhenCfgAllowsThem() = runTest {
        keys.clear()
        assertFalse(brain().ready())
        assertTrue(brain().ask(Purpose.REASON, ask) is BrainReply.Failed)
        keylessAllowed = true
        assertTrue(brain().ready())
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals(BrainProvider.KILO.label, reply.provider)
        assertEquals(null, sent.last().key)
        assertFalse("Authorization" in sent.last().headers)
    }

    @Test
    fun aGatewayThatWantsAnAccountForOneModelIsAskedForItsNext() = runTest {
        // Kilo, Dec 18: most of its free models answer without a key, one says "You need to sign in to use this model".
        keys.clear()
        keylessAllowed = true
        val first = BrainProvider.KILO.models.getValue(Purpose.REASON)[0]
        answers = { if (it.model == first) HttpReply(401, """{"error":{"code":"PAID_MODEL_AUTH_REQUIRED"}}""") else ok("the next one") }
        val brain = brain()
        val reply = brain.ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals(BrainProvider.KILO.models.getValue(Purpose.REASON)[1], reply.model)
        // The gateway itself is not held to be shut: it is asked again the next time.
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        assertTrue(sent.isNotEmpty())
    }

    @Test
    fun onAGatewayAModelThatIsOutOfItsAllowanceRestsAloneAndItsNextOneIsAsked() = runTest {
        // Kilo: an anonymous "too many requests" is about the one model (PROMOTION_MODEL_LIMIT_REACHED), not the gateway.
        keys.clear()
        keylessAllowed = true
        val first = BrainProvider.KILO.models.getValue(Purpose.REASON)[0]
        answers = { if (it.model == first) HttpReply(429, """{"error":{"code":"PROMOTION_MODEL_LIMIT_REACHED"}}""") else ok("the next one") }
        val brain = brain()
        assertEquals(BrainProvider.KILO.models.getValue(Purpose.REASON)[1], (brain.ask(Purpose.REASON, ask) as BrainReply.Text).model)
        // While it rests it is not asked, and the gateway's other models are.
        sent.clear()
        assertTrue(brain.ask(Purpose.REASON, ask) is BrainReply.Text)
        assertTrue(sent.none { it.model == first })
        clock += CloudBrain.REST_MS + 1
        sent.clear()
        brain.ask(Purpose.REASON, ask)
        assertEquals(first, sent.first().model)
        // With every one of its models spent, that is what cfg is told: out of allowance, not unreachable.
        answers = { HttpReply(429, "{}") }
        val spent = brain().ask(Purpose.REASON, ask)
        assertTrue(spent.toString(), spent is BrainReply.Failed && spent.why == BrainReply.Why.BUSY)
    }

    @Test
    fun cloudflaresKeyIsItsAccountAndAToken() = runTest {
        keys.clear()
        keys[BrainProvider.CLOUDFLARE] = "0123abcd : tok_en"
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("Cloudflare", reply.provider)
        assertEquals("https://api.cloudflare.com/client/v4/accounts/0123abcd/ai/v1/chat/completions", sent.single().url)
        assertEquals("tok_en", sent.single().key)
        // One thing where two are needed: nothing is sent, and its page says the key is wrong.
        keys[BrainProvider.CLOUDFLARE] = "justatoken"
        sent.clear()
        val brain = brain()
        assertTrue(brain.ask(Purpose.REASON, ask) is BrainReply.Failed)
        assertTrue(sent.isEmpty())
        assertEquals("refused its key", brain.health(BrainProvider.CLOUDFLARE)?.words)
        // It has no list of its models to ask for.
        assertNull(brain.models(BrainProvider.CLOUDFLARE))
        assertTrue(asked.isEmpty())
    }

    @Test
    fun aModelThatIsOverloadedGivesWayToTheServicesNextOne() = runTest {
        // Kilo, Dec 18: cfg's pick answered 503 for a minute while the gateway's other models were fine, and the job failed.
        keys.clear()
        keylessAllowed = true
        picked = BrainChoice(BrainProvider.KILO, "stealth/glyph-cluster")
        answers = { if (it.model == "stealth/glyph-cluster") HttpReply(503, """{"error":"upstream"}""") else ok("from its next model") }
        val brain = brain()
        val reply = brain.ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals(BrainProvider.KILO.label, reply.provider)
        assertEquals(BrainProvider.KILO.models.getValue(Purpose.REASON).first { it != "stealth/glyph-cluster" }, reply.model)
        assertEquals("answered", brain.health(BrainProvider.KILO)?.words)
        // The same for a service with a key: Google's first model overloaded, its second answers.
        keys[BrainProvider.GOOGLE] = "g-key"
        picked = null
        val first = BrainProvider.GOOGLE.models.getValue(Purpose.REASON)[0]
        answers = { if (it.model == first) HttpReply(529, "{}") else ok("its second") }
        val second = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("Google", second.provider)
        assertEquals(BrainProvider.GOOGLE.models.getValue(Purpose.REASON)[1], second.model)
    }

    @Test
    fun whoReallyAnsweredIsNamedWhenAGatewayPicksTheModelItself() = runTest {
        keys.clear()
        keylessAllowed = true
        answers = { ok("hello", model = "nvidia/nemotron-3.5-super-vl:free") }
        picked = BrainChoice(BrainProvider.KILO, "kilo-auto/free")
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("kilo-auto/free", sent.first().model)
        assertEquals("nvidia/nemotron-3.5-super-vl:free", reply.model)
    }

    @Test
    fun cfgsPickIsAskedFirstWithTheModelHeChose() = runTest {
        keys[BrainProvider.GROQ] = "groq-key"
        picked = BrainChoice(BrainProvider.GROQ, "some/new-model")
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("Groq", reply.provider)
        assertEquals("some/new-model", reply.model)
        assertEquals(1, sent.size)
        // Picked without a model, the service's own choice for the work is asked.
        picked = BrainChoice(BrainProvider.GROQ)
        sent.clear()
        assertEquals(BrainProvider.GROQ.models.getValue(Purpose.REASON).first(), (brain().ask(Purpose.REASON, ask) as BrainReply.Text).model)
    }

    @Test
    fun whenThePickCannotAnswerTheFreeServicesTakeOver() = runTest {
        keys[BrainProvider.GROQ] = "groq-key"
        picked = BrainChoice(BrainProvider.GROQ, "some/new-model")
        answers = { if ("groq" in it.url) HttpReply(429, "{}") else ok("from the next one") }
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("Google", reply.provider)
        // A model of his that is gone gives way to the service's own before anyone else is asked.
        answers = { if (it.model == "some/new-model") HttpReply(404, "{}") else ok("its own model") }
        sent.clear()
        clock += CloudBrain.REST_MS + 1
        assertEquals("Groq", (brain().ask(Purpose.REASON, ask) as BrainReply.Text).provider)
    }

    @Test
    fun aServiceThatBillsCfgIsNeverAskedUnlessHePickedIt() = runTest {
        keys.clear()
        keys[BrainProvider.DEEPSEEK] = "ds-key"
        assertFalse(brain().ready())
        val unpicked = brain().ask(Purpose.REASON, ask)
        assertTrue(unpicked is BrainReply.Failed && unpicked.why == BrainReply.Why.NO_KEY)
        assertTrue(sent.isEmpty())
        // No paid service is in the automatic order for any kind of work.
        Purpose.entries.forEach { purpose -> assertTrue(BrainProvider.order(purpose).none { it.paid }) }

        picked = BrainChoice(BrainProvider.DEEPSEEK)
        assertTrue(brain().ready())
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("DeepSeek", reply.provider)
        assertEquals("https://api.deepseek.com/chat/completions", sent.last().url)
        assertEquals("ds-key", sent.last().key)
    }

    @Test
    fun everyFreeServiceHasItsTurnAndTheNoAccountOnesComeLast() {
        Purpose.entries.forEach { purpose ->
            val order = BrainProvider.order(purpose)
            assertEquals(order.size, order.distinct().size)
            // Every one that bills nothing and is not his own plan (that one is asked only when he picked it).
            assertEquals(BrainProvider.entries.filter { !it.onlyPicked }.toSet(), order.toSet())
            assertTrue(order.dropWhile { !it.keyless }.all { it.keyless })
        }
        // Every service has a model for every kind of work, and an address to ask.
        BrainProvider.entries.forEach { p ->
            Purpose.entries.forEach { assertTrue("${p.name} ${it.name}", p.models.getValue(it).isNotEmpty()) }
            // The one on cfg's laptop has neither an address of its own nor a website for a key: both come with its link.
            assertTrue(p.name, if (p.home) p.baseUrl.isEmpty() else p.baseUrl.startsWith("https://") && !p.baseUrl.endsWith("/"))
            assertTrue(p.name, p.keyless || p.home || p.keyPage.isNotBlank())
        }
    }

    @Test
    fun claudeIsAskedOverAnthropicsOwnInterface() = runTest {
        keys[BrainProvider.CLAUDE] = "sk-ant-test"
        picked = BrainChoice(BrainProvider.CLAUDE)
        answers = {
            HttpReply(200, """{"model":"claude-sonnet-5-5","stop_reason":"end_turn","content":[{"type":"thinking","thinking":""},{"type":"text","text":"The Moto G has 8 GB."}]}""")
        }
        val reply = brain().ask(Purpose.REASON, ask) as BrainReply.Text
        assertEquals("The Moto G has 8 GB.", reply.text)
        assertEquals("Claude", reply.provider)
        assertEquals("claude-sonnet-5-5", reply.model)
        val request = sent.single()
        assertEquals("https://api.anthropic.com/v1/messages", request.url)
        assertEquals("sk-ant-test", request.headers["x-api-key"])
        assertEquals("2026-10-21", request.headers["anthropic-version"])
        assertFalse("Authorization" in request.headers)
    }

    @Test
    fun whenClaudeDeclinesOrIsOutOfCreditTheFreeServicesTakeOver() = runTest {
        keys[BrainProvider.CLAUDE] = "sk-ant-test"
        picked = BrainChoice(BrainProvider.CLAUDE)
        answers = { if ("anthropic" in it.url) HttpReply(200, """{"model":"claude-sonnet-5-5","stop_reason":"refusal","content":[]}""") else ok("from google") }
        val brain = brain()
        assertEquals("Google", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).provider)
        assertEquals("declined that request", brain.health(BrainProvider.CLAUDE)?.words)
        answers = { if ("anthropic" in it.url) HttpReply(402, """{"type":"error","error":{"type":"billing_error"}}""") else ok("from google") }
        assertEquals("Google", (brain.ask(Purpose.REASON, ask) as BrainReply.Text).provider)
        assertEquals("is out of its allowance", brain.health(BrainProvider.CLAUDE)?.words)
    }

    @Test
    fun anOlderClaudeModelIsAskedAgainWithoutWhatItRefuses() = runTest {
        keys[BrainProvider.CLAUDE] = "sk-ant-test"
        picked = BrainChoice(BrainProvider.CLAUDE, "claude-haiku-4-5")
        answers = {
            if ("output_config" in it.body) HttpReply(400, """{"type":"error","error":{"type":"invalid_request_error","message":"effort is not supported"}}""")
            else HttpReply(200, """{"model":"claude-haiku-4-5","stop_reason":"end_turn","content":[{"type":"text","text":"ok"}]}""")
        }
        val reply = brain().ask(Purpose.QUICK, ask) as BrainReply.Text
        assertEquals("claude-haiku-4-5", reply.model)
        assertEquals(2, sent.size)
    }

    @Test
    fun aTestAsksOneSmallQuestionAndSaysHowItWent() = runTest {
        val brain = brain()
        val fine = brain.check(BrainProvider.NVIDIA)
        assertTrue(fine.toString(), fine.ok && fine.words.startsWith("answered in"))
        assertEquals(BrainProvider.NVIDIA.models.getValue(Purpose.QUICK).first(), fine.model)
        assertTrue("Reply with the single word: ok" in sent.last().body)

        answers = { HttpReply(401, "{}") }
        val bad = brain.check(BrainProvider.GOOGLE)
        assertFalse(bad.ok)
        assertEquals("refused its key", bad.words)
        assertEquals("has no key yet", brain.check(BrainProvider.GROQ).words)
        assertEquals("is switched off (the no-account switch)", brain.check(BrainProvider.KILO).words)
        // A test goes out even while the brain's switch is off: it only proves the key.
        switchedOn = false
        answers = { ok("ok") }
        assertTrue(brain.check(BrainProvider.NVIDIA).ok)
    }

    @Test
    fun aServicesOwnListOfModelsIsFetchedWithItsKey() = runTest {
        lists = {
            HttpReply(
                200,
                """{"object":"list","data":[{"id":"nvidia/nv-embedqa-mistral-7b-v2"},{"id":"z-ai/glm-5.3-flash"},{"id":"moonshotai/kimi-k3.1-pro"},{"id":"nvidia/nemotron-3-ultra-550b-a55b"},{"id":"abc/new-model"}]}""",
            )
        }
        val models = brain().models(BrainProvider.NVIDIA)!!
        assertEquals("https://integrate.api.nvidia.com/v1/models", asked.single())
        // Its own picks first, in their order; then the rest by name; nothing that only embeds.
        assertEquals(listOf("nvidia/nemotron-3-ultra-550b-a55b", "z-ai/glm-5.3-flash", "abc/new-model", "moonshotai/kimi-k3.1-pro"), models.map { it.id })
        lists = { HttpReply(401, "{}") }
        assertNull(brain().models(BrainProvider.NVIDIA))
        assertNull(brain().models(BrainProvider.GROQ))
    }

    @Test
    fun whatTheModelThoughtOutLoudIsNotPartOfItsAnswer() = runTest {
        answers = { ok("<think>the user wants RAM figures</think>\nThe Moto G has 8 GB.") }
        assertEquals("The Moto G has 8 GB.", (brain().ask(Purpose.REASON, ask) as BrainReply.Text).text)
    }

    @Test
    fun theRequestIsAPlainChatCompletion() {
        val body = BrainWire.request("some/model", ask, maxTokens = 700)
        assertEquals(
            """{"model":"some/model","messages":[{"role":"system","content":"You are a careful researcher."},{"role":"user","content":"Which budget phone has the most RAM?"}],"max_tokens":700,"temperature":0.3,"stream":false}""",
            body,
        )
        assertEquals("hi", BrainWire.answer("""{"choices":[{"message":{"content":"hi"}}]}"""))
        assertEquals(null, BrainWire.answer("""{"choices":[]}"""))
        assertEquals(null, BrainWire.answer("not json"))
        assertTrue(BrainWire.ranOut("""{"choices":[{"finish_reason":"length","message":{"content":null}}]}"""))
        assertFalse(BrainWire.ranOut("""{"choices":[{"finish_reason":"stop","message":{"content":"hi"}}]}"""))
    }

    @Test
    fun aGatewaysListSaysWhichModelsAreFreeAndWhichOnlyDrawOrSing() {
        // The shape Kilo's gateway sends (Dec 18), cut down.
        val all = BrainModels.parse(
            """{"data":[
              {"id":"nvidia/nemotron-3-ultra-550b-a55b:free","name":"NVIDIA: Nemotron 3 Ultra (free)","isFree":true,"mayTrainOnYourPrompts":true,"architecture":{"output_modalities":["text"]},"pricing":{"prompt":"0","completion":"0"}},
              {"id":"stealth/glyph-cluster","name":"Glyph Cluster","isFree":true,"mayTrainOnYourPrompts":false,"architecture":{"output_modalities":["text"]}},
              {"id":"google/lyria-4","name":"Lyria 4","isFree":true,"architecture":{"output_modalities":["audio"]}},
              {"id":"openai/gpt-6-sol","name":"GPT-6 Sol","isFree":false,"pricing":{"prompt":"0.000002","completion":"0.00001"}},
              {"id":"scaledown/toolcall:free","name":"Toolcall","isFree":true}
            ]}""",
        )
        assertEquals(4, all.size)
        val offered = BrainModels.offered(BrainProvider.KILO, all)
        assertEquals(listOf("nvidia/nemotron-3-ultra-550b-a55b:free", "stealth/glyph-cluster"), offered.map { it.id })
        assertEquals(true, offered[0].trains)
        assertEquals("NVIDIA: Nemotron 3 Ultra (free)", offered[0].name)
        // A plain list as most services send it: every model is one cfg may call.
        assertEquals(listOf("a", "b"), BrainModels.parse("""{"object":"list","data":[{"id":"a","object":"model"},{"id":"b"}]}""").map { it.id })
        assertTrue(BrainModels.parse("not json").isEmpty())
    }

    @Test
    fun aServiceIsFoundByWhatCfgCallsIt() {
        assertEquals(BrainChoice(BrainProvider.GOOGLE), BrainProvider.named("Gemini"))
        assertEquals(BrainChoice(BrainProvider.GOOGLE), BrainProvider.named("the Google one"))
        // The phone hears "Groq" as "grok" and "Claude" as "cloud".
        assertEquals(BrainChoice(BrainProvider.GROQ), BrainProvider.named("grok"))
        assertEquals(BrainChoice(BrainProvider.CLAUDE), BrainProvider.named("cloud"))
        assertEquals(BrainChoice(BrainProvider.DEEPSEEK), BrainProvider.named("deep seek"))
        assertEquals(BrainChoice(BrainProvider.OPENROUTER), BrainProvider.named("open router"))
        assertEquals(BrainChoice(BrainProvider.KILO), BrainProvider.named("Kilo"))
        assertEquals(BrainChoice(BrainProvider.CLAUDE, "claude-sonnet-5-5"), BrainProvider.named("sonnet"))
        assertEquals(BrainChoice(BrainProvider.CLAUDE, "claude-opus-5-5"), BrainProvider.named("Claude Opus"))
        // His Claude plan is asked through the laptop, and goes by either.
        assertEquals(BrainChoice(BrainProvider.PLAN), BrainProvider.named("the laptop"))
        assertEquals(BrainChoice(BrainProvider.PLAN), BrainProvider.named("my Claude plan"))
        assertEquals(BrainChoice(BrainProvider.PLAN), BrainProvider.named("my subscription"))
        assertNull(BrainProvider.named("the toaster"))
        assertNull(BrainProvider.named(""))
    }
}
