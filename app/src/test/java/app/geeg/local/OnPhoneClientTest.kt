package app.geeg.local

import app.geeg.keys.ApiKey
import app.geeg.providers.ChatMessage
import app.geeg.providers.OnPhoneClient
import app.geeg.providers.ProviderResult
import java.io.File
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class OnPhoneClientTest {

    @get:Rule
    val dir = TemporaryFolder()

    private var seen: List<Pair<String, String>> = emptyList()
    private var reply = "<think>hmm</think>\nHello there."
    private val engine = LocalEngine { _, messages, _ ->
        seen = messages
        reply
    }
    private val files = object : PhoneModelFiles {
        override val folder: String get() = dir.root.absolutePath
    }
    private val client = OnPhoneClient(engine, files)
    private val key = ApiKey("none")

    private fun putModel(model: PhoneModel = PhoneModel.QWEN35_4B) = File(dir.root, model.fileName).writeText("gguf")

    @Test
    fun withoutTheFileTheModelIsUnavailable() = runTest {
        val result = client.complete(PhoneModel.QWEN35_4B.id, listOf(ChatMessage(ChatMessage.Role.USER, "hi")), key)
        assertEquals(ProviderResult.Failure.Kind.UNAVAILABLE, (result as ProviderResult.Failure).kind)
    }

    @Test
    fun answersWithTheCommandPromptAndDropsTheThinking() = runTest {
        putModel()
        val result = client.complete(PhoneModel.QWEN35_4B.id, listOf(ChatMessage(ChatMessage.Role.USER, "hi")), key)

        assertEquals("Hello there.", (result as ProviderResult.Success).text)
        assertEquals("qwen3.5-4b-abliterated", result.model)
        assertEquals("system" to LOCAL_SYSTEM_PROMPT, seen.first())
        assertEquals("user" to "hi", seen.last())
    }

    @Test
    fun longConversationsKeepTheNewestMessagesWithinTheBudget() = runTest {
        putModel()
        val old = (1..20).map { ChatMessage(ChatMessage.Role.USER, "x".repeat(1_000)) }
        client.complete(PhoneModel.QWEN35_4B.id, old + ChatMessage(ChatMessage.Role.USER, "latest"), key)

        assertEquals("latest", seen.last().second)
        assertTrue(seen.drop(1).sumOf { it.second.length } <= OnPhoneClient.MAX_PROMPT_CHARS)
    }

    @Test
    fun theWindowStartStaysPutUntilTheWindowIsFullThenJumpsHalfAWindow() {
        val all = (0 until 21).map { ChatMessage(ChatMessage.Role.USER, "m$it " + "x".repeat(500 - "m$it ".length)) }
        fun first(n: Int) = client.recent(all.take(n)).first().text.substringBefore(' ')
        // 12 messages fill the window; the 13th makes it jump to keep half (6 messages).
        assertEquals(listOf("m0", "m0"), listOf(first(5), first(12)))
        assertEquals(List(7) { "m7" }, (13..19).map(::first))
        assertEquals("m15", first(21))
        // A different conversation starts again from its own beginning.
        val other = listOf(ChatMessage(ChatMessage.Role.USER, "new chat"))
        assertEquals(other, client.recent(other))
    }

    @Test
    fun aJumpLandsOnSomethingCfgSaid() {
        val all = (0 until 14).map {
            ChatMessage(if (it % 2 == 0) ChatMessage.Role.USER else ChatMessage.Role.ASSISTANT, "m$it " + "x".repeat(495))
        }
        assertEquals(ChatMessage.Role.USER, client.recent(all).first().role)
    }

    @Test
    fun aModelErrorIsAFailureNotACrash() = runTest {
        putModel()
        val failing = OnPhoneClient({ _, _, _ -> error("out of memory") }, files)
        val result = failing.complete(PhoneModel.QWEN35_4B.id, listOf(ChatMessage(ChatMessage.Role.USER, "hi")), key)
        assertEquals(ProviderResult.Failure.Kind.SERVER, (result as ProviderResult.Failure).kind)
    }

    @Test
    fun theChangingReminderDoesNotBreakTheCacheOfTheHistory() = runTest {
        putModel()
        var turn = 0
        val smart = OnPhoneClient(engine, files, system = { listOf("fixed rules", "Keep in mind: turn ${++turn}") })
        val u = ChatMessage.Role.USER
        val a = ChatMessage.Role.ASSISTANT
        val first = listOf(ChatMessage(u, "hi"), ChatMessage(a, "Hello."), ChatMessage(u, "write a poem"))
        smart.complete(PhoneModel.QWEN35_4B.id, first, key)
        val turn1 = seen
        smart.complete(PhoneModel.QWEN35_4B.id, first + ChatMessage(a, "Roses.") + ChatMessage(u, "another"), key)
        val turn2 = seen

        // What the engine saved last turn (everything before the newest message) starts this turn's prompt.
        val saved = turn1.dropLast(1)
        assertEquals(saved, turn2.take(saved.size))
        assertEquals("system" to "fixed rules", turn2.first())
        assertEquals(1, turn2.count { it.first == "system" })
        // The reminder is still read, this turn only, just after cfg's words.
        assertEquals("user" to "another\n\nKeep in mind: turn 2\n\n" + PhonePrompt.closing("another"), turn2.last())
        assertEquals("user" to "write a poem", turn2[turn2.size - 3])
    }

    @Test
    fun theNotesEndByPointingBackAtWhatCfgSaid() {
        // Live on the N30: "hi" in front of the notes got "I understand the context about cfg's schedule and time zone."
        val built = PhonePrompt.build(listOf("rules", "Keep in mind: it's late night."), listOf("user" to "hi"))
        val last = built.last().second
        assertTrue(last.startsWith("hi\n\nKeep in mind"))
        assertTrue(last.endsWith("Reply only to cfg's message: \"hi\")"))
        assertTrue("not cfg speaking" in last)
        // A long or many-line message is pointed at, not repeated.
        assertTrue(PhonePrompt.closing("x".repeat(400)).endsWith("cfg's message above)"))
        assertTrue(PhonePrompt.closing("one\ntwo").endsWith("cfg's message above)"))
        // No notes, no closing line.
        assertEquals(listOf("system" to "rules", "user" to "hi"), PhonePrompt.build(listOf("rules"), listOf("user" to "hi")))
    }

    @Test
    fun withoutAReminderThePromptIsUnchanged() {
        val history = listOf("user" to "hi", "assistant" to "Hello.", "user" to "bye")
        assertEquals(listOf("system" to "rules") + history, PhonePrompt.build(listOf("rules"), history))
        assertEquals(
            listOf("system" to "rules", "user" to "hi", "assistant" to "Hello.", "system" to "note"),
            PhonePrompt.build(listOf("rules", "note"), history.dropLast(1)),
        )
    }

    @Test
    fun theWarmUpReadsExactlyTheStartTheNextAnswerWillUse() = runTest {
        putModel()
        var warmed: List<Pair<String, String>> = emptyList()
        val warming = object : LocalEngine {
            override suspend fun chat(model: File, messages: List<Pair<String, String>>, maxTokens: Int): String {
                seen = messages
                return reply
            }
            override suspend fun warmUp(model: File, messages: List<Pair<String, String>>) { warmed = messages }
        }
        val phone = OnPhoneClient(warming, files)
        val history = listOf(
            ChatMessage(ChatMessage.Role.USER, "plan my saturday"),
            ChatMessage(ChatMessage.Role.ASSISTANT, "Beach in the morning, tacos after."),
        )
        phone.warm(PhoneModel.QWEN35_4B.id, history)
        phone.complete(PhoneModel.QWEN35_4B.id, history + ChatMessage(ChatMessage.Role.USER, "and sunday?"), key)

        // Everything before cfg's new message is the same, so the engine reuses what the warm-up read.
        assertEquals(seen.dropLast(1), warmed.dropLast(1))
        assertEquals("user" to "and sunday?", seen.last())
    }

    @Test
    fun aRealQuestionStopsTheWarmUpFirst() = runTest {
        putModel()
        var warmStopped = false
        val slow = object : LocalEngine {
            override suspend fun chat(model: File, messages: List<Pair<String, String>>, maxTokens: Int) = reply
            override suspend fun warmUp(model: File, messages: List<Pair<String, String>>) {
                try { kotlinx.coroutines.awaitCancellation() } finally { warmStopped = true }
            }
        }
        val phone = OnPhoneClient(slow, files)
        val job = PhoneWarm.start(backgroundScope) { phone.warm(PhoneModel.QWEN35_4B.id, emptyList()) }
        runCurrent()
        val result = phone.complete(PhoneModel.QWEN35_4B.id, listOf(ChatMessage(ChatMessage.Role.USER, "hi")), key)

        assertTrue(warmStopped && job.isCancelled)
        assertEquals("Hello there.", (result as ProviderResult.Success).text)
    }

    @Test
    fun warmOnlyWhenThePhoneModelIsThereAndNoCallIsStarting() {
        assertTrue(PhoneWarm.worthIt(modelOnPhone = true, inCall = false))
        assertTrue(!PhoneWarm.worthIt(modelOnPhone = false, inCall = false))
        assertTrue(!PhoneWarm.worthIt(modelOnPhone = true, inCall = true))
    }
}
