package app.geeg.local

import app.geeg.keys.ApiKey
import app.geeg.providers.ChatMessage
import app.geeg.providers.OnPhoneClient
import app.geeg.providers.ProviderResult
import java.io.File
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
    fun theWindowStartStaysPutForSeveralTurnsSoThePromptCacheHolds() {
        val all = (0 until 19).map { ChatMessage(ChatMessage.Role.USER, "m$it " + "x".repeat(496 - "m$it ".length + 4)) }
        val starts = (14..18).map { n -> client.recent(all.take(n)).first().text.substringBefore(' ') }
        assertEquals(listOf("m6", "m6", "m6", "m6", "m6"), starts)
        assertEquals("m12", client.recent(all).first().text.substringBefore(' '))
        assertEquals(all.take(5), client.recent(all.take(5)))
    }

    @Test
    fun aModelErrorIsAFailureNotACrash() = runTest {
        putModel()
        val failing = OnPhoneClient({ _, _, _ -> error("out of memory") }, files)
        val result = failing.complete(PhoneModel.QWEN35_4B.id, listOf(ChatMessage(ChatMessage.Role.USER, "hi")), key)
        assertEquals(ProviderResult.Failure.Kind.SERVER, (result as ProviderResult.Failure).kind)
    }
}
