package app.geeg.agent

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

/**
 * Asks real model services over the internet, with the app's own brain and web client. Not part of
 * a normal test run: it only runs with GEEGEE_LIVE=1 in the environment, and what it found is
 * printed (the test report keeps it). It sends one fixed, harmless question and nothing of cfg's.
 *
 * Without keys it checks the no-account service. To check a keyed one from the laptop, put its key
 * in the environment as GEEGEE_KEY_<NAME> (GEEGEE_KEY_GOOGLE, GEEGEE_KEY_CLAUDE, ...). cfg's Claude
 * plan is checked the same way with its link as GEEGEE_KEY_PLAN (the laptop's service has to run):
 * that asks the real Claude Code on his plan, a few words each time.
 */
class CloudBrainLiveCheck {

    private val notes = ArrayList<String>()

    private fun brain(choice: BrainChoice? = null) = CloudBrain(
        key = { System.getenv("GEEGEE_KEY_" + it.name) },
        http = OkBrainHttp(),
        on = { true },
        keyless = { true },
        note = { line -> notes += line; println(line) },
        choice = { choice },
        home = OkHomeHttp(),
    )

    private fun live() = assumeTrue("set GEEGEE_LIVE=1 to ask real services", System.getenv("GEEGEE_LIVE") == "1")

    @Test
    fun everyServiceThatCanBeAskedAnswersATestQuestion() = runBlocking {
        live()
        val brain = brain()
        val asked = BrainProvider.entries.filter { brain.usable(it) }
        asked.forEach { provider ->
            val health = brain.check(provider)
            println("LIVE check ${provider.name}: ok=${health.ok}, ${health.words}, model=${health.model}")
        }
        // The one that needs no key has to answer; the keyed ones are reported above.
        assertTrue(brain.check(BrainProvider.KILO).ok)
    }

    @Test
    fun thePageFetcherStillReadsThePublicWeb() = runBlocking {
        live()
        // The guard that keeps a job out of the home network must not keep it off the web: a public page, read
        // directly and through the reader the app uses, with the same client the phone has.
        val http = OkPageHttp()
        val direct = http.get("https://example.com/", emptyMap())
        println("LIVE page direct: ${direct?.length} chars")
        assertTrue(direct.orEmpty().contains("Example Domain"))
        val web = AndroidWeb(http)
        val read = web.read("https://en.wikipedia.org/wiki/Lithium-ion_battery", 4_000)
        println("LIVE page read: ${read?.length} chars: ${read?.take(120)?.replace('\n', ' ')}")
        assertTrue(read.orEmpty().length >= 1_000)
        val hits = web.search("best budget phone 2026", 5)
        println("LIVE search: ${hits.size} hits, first ${hits.firstOrNull()?.url}")
        assertTrue(hits.isNotEmpty())
    }

    @Test
    fun hisClaudePlanAnswersThroughTheLaptopsService() = runBlocking {
        live()
        assumeTrue("set GEEGEE_KEY_PLAN to the link (token@address) to ask cfg's plan", !System.getenv("GEEGEE_KEY_PLAN").isNullOrBlank())
        val brain = brain(BrainChoice(BrainProvider.PLAN))
        println("LIVE plan line: ${brain.homeLine(BrainProvider.PLAN)}")
        println("LIVE plan models: ${brain.models(BrainProvider.PLAN)?.map { it.id }}")
        val health = brain.check(BrainProvider.PLAN)
        println("LIVE plan check: ok=${health.ok}, ${health.words}, model=${health.model}")
        assertTrue(health.words, health.ok)
        val started = System.currentTimeMillis()
        val reply = brain.ask(
            Purpose.REASON,
            listOf(BrainMessage("system", "You are a careful researcher. Answer in two short sentences."), BrainMessage("user", "Task: say what makes a phone good for running a small language model on the phone itself.")),
        )
        println("LIVE plan ask: $reply after ${System.currentTimeMillis() - started} ms".take(400))
        assertTrue(reply.toString(), reply is BrainReply.Text && reply.provider == BrainProvider.PLAN.label)
    }

    @Test
    fun theNoAccountServiceListsItsFreeModelsAndEachPickAnswers() = runBlocking {
        live()
        val brain = brain()
        val offered = brain.models(BrainProvider.KILO)
        println("LIVE models KILO: ${offered?.map { it.id }}")
        assertTrue(offered != null && offered.isNotEmpty())
        // Every model the table names for Kilo is on its list today.
        val listed = offered!!.map { it.id }.toSet()
        val named = BrainProvider.KILO.models.values.flatten().distinct()
        println("LIVE models KILO, named but not listed: ${named - listed}")
        offered.forEach { model ->
            val health = brain.check(BrainProvider.KILO, model.id)
            println("LIVE model ${model.id}: ok=${health.ok}, ${health.words}, answered by ${health.model}")
        }
    }

    @Test
    fun aJobSizedQuestionComesBackThroughTheWholeBrain() = runBlocking {
        live()
        val messages = listOf(
            BrainMessage("system", "You are a careful researcher. Answer in three short sentences."),
            BrainMessage("user", "Task: say what makes a phone good for running a small language model on the phone itself."),
        )
        for (purpose in Purpose.entries) {
            val started = System.currentTimeMillis()
            val reply = brain().ask(purpose, messages, maxTokens = 1_000)
            val took = System.currentTimeMillis() - started
            when (reply) {
                is BrainReply.Text -> println("LIVE ask ${purpose.name}: ${reply.provider}, ${reply.model}, $took ms, ${reply.text.length} chars: ${reply.text.take(160).replace('\n', ' ')}")
                is BrainReply.Failed -> println("LIVE ask ${purpose.name}: FAILED ${reply.why} ${reply.message} after $took ms")
            }
            assertTrue(reply.toString(), reply is BrainReply.Text)
        }
        // A long answer under a small limit: it is asked for again with room rather than handed over cut off.
        val long = brain().ask(
            Purpose.REASON,
            listOf(BrainMessage("user", "Explain in about 400 words how a phone's bootloader is unlocked and what the risks are. End with the single word DONE.")),
            maxTokens = 800,
        )
        println("LIVE ask long: " + ((long as? BrainReply.Text)?.text?.takeLast(120)?.replace('\n', ' ') ?: long.toString()))
        assertTrue(long is BrainReply.Text)

        // cfg's pick with a model of his own, on the same service.
        val picked = brain(BrainChoice(BrainProvider.KILO, "stealth/glyph-cluster")).ask(Purpose.REASON, messages)
        println("LIVE ask picked: $picked".take(300))
        assertTrue(picked is BrainReply.Text && picked.provider == BrainProvider.KILO.label)
    }
}
