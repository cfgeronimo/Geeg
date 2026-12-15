package app.geeg.router

import app.geeg.keys.ApiKey
import app.geeg.providers.ChatClient
import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import app.geeg.providers.ProviderResult
import app.geeg.router.Attempt.Outcome
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Test

/** Phase 2 routing: the phone first for quick work, the laptop then the cloud for harder work. */
class PhoneFirstRoutingTest {

    private val unavailable = ProviderResult.Failure(ProviderResult.Failure.Kind.UNAVAILABLE, "not here")
    private val calls = mutableListOf<Provider>()
    private val answers = Provider.entries.associateWith<Provider, ProviderResult> {
        ProviderResult.Success("from ${it.name}", 1, 1, "m-${it.name}")
    }.toMutableMap()
    private val keys = Provider.entries.associateWith { ApiKey("k-${it.name}") }.toMutableMap()

    private val router = ModelRouter(
        clients = Provider.entries.associateWith { provider ->
            object : ChatClient {
                override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey): ProviderResult {
                    calls += provider
                    return answers.getValue(provider)
                }
            }
        },
        keys = { keys[it] },
        models = { "m-${it.name}" },
        spend = object : SpendLedger {
            override suspend fun allows(provider: Provider) = true
            override suspend fun record(provider: Provider, inputTokens: Long, outputTokens: Long) = Unit
        },
        policy = RoutePolicy.PhoneFirst,
    )

    private fun ask(text: String) = listOf(ChatMessage(ChatMessage.Role.USER, text))

    @Test
    fun quickQuestionsAndCommandsStayOnThePhone() = runTest {
        val result = router.send(ask("play Hey Jude"))
        assertEquals(Provider.ON_PHONE, (result as RouteResult.Answered).provider)
        assertEquals(listOf(Provider.ON_PHONE), calls)
    }

    @Test
    fun harderWorkStepsUpToTheLaptopFirst() = runTest {
        val result = router.send(ask("Draft an email to my landlord about the heating"))
        assertEquals(Provider.LAPTOP, (result as RouteResult.Answered).provider)
    }

    @Test
    fun awayFromHomeHarderWorkGoesToTheCloud() = runTest {
        answers[Provider.LAPTOP] = unavailable
        val result = router.send(ask("Refactor this function to fix the bug"))
        result as RouteResult.Answered
        assertEquals(Provider.CLAUDE, result.provider)
        assertEquals(listOf(Attempt(Provider.LAPTOP, Outcome.UNAVAILABLE, "not here")), result.attempts)
    }

    @Test
    fun withoutAPhoneModelOrLaptopQuickWorkGoesToChatGpt() = runTest {
        answers[Provider.ON_PHONE] = unavailable
        answers[Provider.LAPTOP] = unavailable
        val result = router.send(ask("ideas for dinner"))
        assertEquals(Provider.CHATGPT, (result as RouteResult.Answered).provider)
    }

    @Test
    fun aHandPickGoesFirst() = runTest {
        router.send(ask("ideas for dinner"), pick = Provider.DEEPSEEK)
        assertEquals(Provider.DEEPSEEK, calls.first())
    }

    @Test
    fun thePhoneNeedsNoKey() = runTest {
        keys.remove(Provider.ON_PHONE)
        val result = router.send(ask("hello"))
        assertEquals(Provider.ON_PHONE, (result as RouteResult.Answered).provider)
    }

    @Test
    fun phoneOnlyWithTheModelMissingPointsToSettings() = runTest {
        val phoneOnly = ModelRouter(
            clients = Provider.entries.associateWith { provider ->
                object : ChatClient {
                    override suspend fun complete(model: String, messages: List<ChatMessage>, apiKey: ApiKey) =
                        answers.getValue(provider)
                }
            },
            keys = { keys[it] },
            models = { "m-${it.name}" },
            spend = object : SpendLedger {
                override suspend fun allows(provider: Provider) = true
                override suspend fun record(provider: Provider, inputTokens: Long, outputTokens: Long) = Unit
            },
            policy = RoutePolicy.PhoneOnly,
        )
        answers[Provider.ON_PHONE] = unavailable

        assertEquals(RouteResult.NeedsKey, phoneOnly.send(ask("hello")))
    }

    @Test
    fun onlyTheLaptopBeingAwayIsAFailureNotMissingSetup() = runTest {
        answers[Provider.LAPTOP] = unavailable
        answers[Provider.CLAUDE] = ProviderResult.Failure(ProviderResult.Failure.Kind.SERVER, "down")
        answers[Provider.CHATGPT] = ProviderResult.Failure(ProviderResult.Failure.Kind.SERVER, "down")
        answers[Provider.DEEPSEEK] = ProviderResult.Failure(ProviderResult.Failure.Kind.SERVER, "down")
        answers[Provider.ON_PHONE] = ProviderResult.Failure(ProviderResult.Failure.Kind.SERVER, "down")

        assert(router.send(ask("Draft an email to my landlord about the heating")) is RouteResult.AllFailed)
    }

    @Test
    fun nothingSetUpAtAllAsksForAKey() = runTest {
        answers[Provider.ON_PHONE] = unavailable
        keys.clear()
        assertEquals(RouteResult.NeedsKey, router.send(ask("hello")))
    }
}
