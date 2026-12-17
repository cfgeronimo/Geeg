package app.geeg.router

import app.geeg.keys.ApiKey
import app.geeg.providers.ChatClient
import app.geeg.providers.ChatMessage
import app.geeg.providers.ChatMessage.Role
import app.geeg.providers.Provider
import app.geeg.providers.Provider.CHATGPT
import app.geeg.providers.Provider.CLAUDE
import app.geeg.providers.Provider.DEEPSEEK
import app.geeg.providers.ProviderResult
import app.geeg.providers.ProviderResult.Failure
import app.geeg.providers.ProviderResult.Success
import app.geeg.router.Attempt.Outcome
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ModelRouterTest {

    private val calls = mutableListOf<Provider>()
    private val clients = Provider.entries.associateWith { FakeClient(it) }
    private val keys = Provider.entries.associateWith { ApiKey("sk-test-FAKE-${it.ordinal}") }.toMutableMap()
    private val ledger = FakeLedger()
    private val router = ModelRouter(
        clients = clients,
        keys = { keys[it] },
        models = { "model-of-${it.name.lowercase()}" },
        spend = ledger,
    )

    private val planning = listOf(ChatMessage(Role.USER, "Plan my week"))
    private val quick = listOf(ChatMessage(Role.USER, "How tall is a giraffe?"))
    private val bulk = listOf(ChatMessage(Role.USER, "Summarise this: " + "word ".repeat(400)))

    @Test
    fun planningTriesClaudeThenChatGptThenDeepSeek() = runTest {
        failEverywhere()

        router.send(planning)

        assertEquals(listOf(CLAUDE, CHATGPT, DEEPSEEK), calls)
    }

    @Test
    fun quickGenerationTriesChatGptThenClaudeThenDeepSeek() = runTest {
        failEverywhere()

        router.send(quick)

        assertEquals(listOf(CHATGPT, CLAUDE, DEEPSEEK), calls)
    }

    @Test
    fun bulkReadingTriesDeepSeekThenClaudeThenChatGpt() = runTest {
        failEverywhere()

        router.send(bulk)

        assertEquals(listOf(DEEPSEEK, CLAUDE, CHATGPT), calls)
    }

    @Test
    fun aManualPickGoesFirstAndFallbackStillApplies() = runTest {
        failEverywhere()

        router.send(planning, pick = DEEPSEEK)

        assertEquals(listOf(DEEPSEEK, CLAUDE, CHATGPT), calls)
    }

    @Test
    fun theFirstProviderAnswersWithoutEarlierAttempts() = runTest {
        val result = router.send(planning)

        assertEquals(RouteResult.Answered("answer from CLAUDE", CLAUDE, "model-of-claude", emptyList()), result)
        assertEquals(listOf(CLAUDE), calls)
    }

    @Test
    fun theClientGetsTheModelTheConversationAndItsOwnKey() = runTest {
        router.send(planning, pick = CHATGPT)

        val client = clients.getValue(CHATGPT)
        assertEquals("model-of-chatgpt", client.lastModel)
        assertEquals(planning, client.lastMessages)
        assertEquals(keys[CHATGPT], client.lastKey)
    }

    @Test
    fun paidModelsGetOnlyTheNewestMessageAndNoSecrets() = runTest {
        val chat = listOf(
            ChatMessage(Role.USER, "My sister lives on Elm Street"),
            ChatMessage(Role.ASSISTANT, "Noted."),
            ChatMessage(Role.USER, "Plan my week"),
        )
        router.send(chat, pick = CLAUDE)
        assertEquals(listOf(ChatMessage(Role.USER, "Plan my week")), clients.getValue(CLAUDE).lastMessages)

        calls.clear()
        val secret = router.send(listOf(ChatMessage(Role.USER, "my bank PIN is 1234, plan around it")), pick = CLAUDE)
        assertTrue(CLAUDE !in calls)
        assertFalse(secret is RouteResult.Answered && secret.provider == CLAUDE)
    }

    @Test
    fun aProviderWithoutAKeyIsSkipped() = runTest {
        keys.remove(CLAUDE)

        val result = router.send(planning) as RouteResult.Answered

        assertEquals(CHATGPT, result.provider)
        assertEquals(listOf(Attempt(CLAUDE, Outcome.NO_KEY, "Claude has no API key")), result.attempts)
        assertEquals(listOf(CHATGPT), calls)
    }

    @Test
    fun aProviderAtItsCapIsSkipped() = runTest {
        ledger.blocked += CLAUDE

        val result = router.send(planning) as RouteResult.Answered

        assertEquals(CHATGPT, result.provider)
        assertEquals(
            listOf(Attempt(CLAUDE, Outcome.CAP_REACHED, "Claude reached today's spending cap")),
            result.attempts,
        )
        assertEquals(listOf(CHATGPT), calls)
    }

    @Test
    fun everyFailureKindFallsThroughToTheNextProvider() = runTest {
        for (kind in Failure.Kind.entries) {
            calls.clear()
            clients.getValue(CLAUDE).result = Failure(kind, "Claude failed with $kind")

            val result = router.send(planning) as RouteResult.Answered

            assertEquals(kind.name, CHATGPT, result.provider)
            assertEquals(
                listOf(Attempt(CLAUDE, Outcome.valueOf(kind.name), "Claude failed with $kind")),
                result.attempts,
            )
            assertEquals(listOf(CLAUDE, CHATGPT), calls)
        }
    }

    @Test
    fun theLastProviderCanStillAnswer() = runTest {
        keys.remove(CLAUDE)
        clients.getValue(CHATGPT).result = Failure(Failure.Kind.RATE_LIMIT, "ChatGPT rate limit")

        val result = router.send(planning) as RouteResult.Answered

        assertEquals(DEEPSEEK, result.provider)
        assertEquals(listOf(Outcome.NO_KEY, Outcome.RATE_LIMIT), result.attempts.map { it.outcome })
        assertEquals(listOf(CLAUDE, CHATGPT), result.attempts.map { it.provider })
    }

    @Test
    fun noKeysAtAllNeedsAKey() = runTest {
        keys.clear()

        assertEquals(RouteResult.NeedsKey, router.send(planning))
        assertTrue(calls.isEmpty())
    }

    @Test
    fun noKeysNeedsAKeyEvenWhenCapsAreReached() = runTest {
        keys.clear()
        ledger.blocked += Provider.entries

        assertEquals(RouteResult.NeedsKey, router.send(planning))
    }

    @Test
    fun allFailedListsOneAttemptPerProviderInOrder() = runTest {
        keys.remove(CLAUDE)
        ledger.blocked += CHATGPT
        clients.getValue(DEEPSEEK).result = Failure(Failure.Kind.NETWORK, "Could not reach DeepSeek")

        val result = router.send(planning)

        assertEquals(
            RouteResult.AllFailed(
                listOf(
                    Attempt(CLAUDE, Outcome.NO_KEY, "Claude has no API key"),
                    Attempt(CHATGPT, Outcome.CAP_REACHED, "ChatGPT reached today's spending cap"),
                    Attempt(DEEPSEEK, Outcome.NETWORK, "Could not reach DeepSeek"),
                ),
            ),
            result,
        )
    }

    @Test
    fun spendIsRecordedForTheProviderThatAnswered() = runTest {
        clients.getValue(CLAUDE).result = Failure(Failure.Kind.SERVER, "Claude had a server problem")
        clients.getValue(CHATGPT).result = Success("Hi", inputTokens = 120, outputTokens = 45, model = "m")

        router.send(planning)

        assertEquals(listOf(Triple(CHATGPT, 120L, 45L)), ledger.recorded)
    }

    @Test
    fun nothingIsRecordedWhenNobodyAnswers() = runTest {
        failEverywhere()

        router.send(planning)

        assertTrue(ledger.recorded.isEmpty())
    }

    @Test
    fun nothingIsRecordedForSkippedProviders() = runTest {
        keys.clear()
        router.send(planning)
        ledger.blocked += Provider.entries
        keys[CLAUDE] = ApiKey("sk-test-FAKE-0000")
        router.send(planning)

        assertTrue(ledger.recorded.isEmpty())
    }

    @Test
    fun cancellingDuringACallDoesNotFallThrough() = runTest {
        val started = CompletableDeferred<Unit>()
        clients.getValue(CLAUDE).onCall = {
            started.complete(Unit)
            awaitCancellation()
        }
        val sending = async { router.send(planning) }
        started.await()

        sending.cancelAndJoin()

        assertTrue(sending.isCancelled)
        assertEquals(listOf(CLAUDE), calls)
        assertTrue(ledger.recorded.isEmpty())
    }

    @Test
    fun aCancellationThrownByAClientIsNotTurnedIntoAFallback() = runTest {
        clients.getValue(CLAUDE).onCall = { throw CancellationException("stopped") }

        val sending = async { router.send(planning) }
        sending.join()

        assertTrue(sending.getCompletionExceptionOrNull() is CancellationException)
        assertEquals(listOf(CLAUDE), calls)
    }

    @Test
    fun attemptMessagesNeverHoldAKey() = runTest {
        keys.remove(CLAUDE)
        ledger.blocked += CHATGPT
        clients.getValue(DEEPSEEK).result = Failure(Failure.Kind.AUTH, "DeepSeek rejected the API key")

        val text = router.send(planning).toString()

        assertFalse(text, "sk-test-FAKE" in text)
    }

    @Test(expected = IllegalArgumentException::class)
    fun aRouterWithoutAllThreeClientsIsRejected() {
        ModelRouter(clients - DEEPSEEK, keys = { null }, models = { "m" }, spend = ledger)
    }

    private fun failEverywhere() {
        for ((provider, client) in clients) {
            client.result = Failure(Failure.Kind.SERVER, "${provider.displayName} had a server problem")
        }
    }

    private inner class FakeClient(private val provider: Provider) : ChatClient {
        var result: ProviderResult? = null
        var onCall: (suspend () -> Unit)? = null
        var lastModel: String? = null
        var lastMessages: List<ChatMessage>? = null
        var lastKey: ApiKey? = null

        override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult {
            calls += provider
            lastModel = model
            lastMessages = messages
            lastKey = apiKey
            onCall?.invoke()
            return result ?: Success("answer from $provider", inputTokens = 10, outputTokens = 20, model = model)
        }
    }

    private class FakeLedger : SpendLedger {
        val blocked = mutableSetOf<Provider>()
        val recorded = mutableListOf<Triple<Provider, Long, Long>>()

        override suspend fun allows(provider: Provider): Boolean = provider !in blocked

        override suspend fun record(provider: Provider, inputTokens: Long, outputTokens: Long) {
            recorded += Triple(provider, inputTokens, outputTokens)
        }
    }
}
