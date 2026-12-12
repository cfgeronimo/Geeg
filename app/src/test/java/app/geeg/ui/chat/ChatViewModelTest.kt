package app.geeg.ui.chat

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import app.geeg.providers.ChatMessage
import app.geeg.providers.ChatMessage.Role
import app.geeg.providers.Provider
import app.geeg.router.Attempt
import app.geeg.router.Attempt.Outcome
import app.geeg.router.RouteResult
import app.geeg.ui.chat.ChatItem.Problem
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class ChatViewModelTest {

    private val router = FakeRouter()
    private val spentToday = MutableStateFlow(0L)
    private lateinit var viewModel: ChatViewModel

    private val state get() = viewModel.state.value

    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
        viewModel = ChatViewModel(router, spentToday)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    @Test
    fun startsEmptyOnAuto() {
        assertEquals(ChatUiState(), state)
        assertNull(state.pick)
    }

    @Test
    fun sendShowsTheMessageAndCallsTheRouter() {
        viewModel.send("Hello")

        assertEquals(listOf(ChatItem.User(0, "Hello")), state.items)
        assertTrue(state.sending)
        assertEquals(listOf(Call(listOf(user("Hello")), null)), router.calls)
    }

    @Test
    fun answerIsAddedWithItsProviderModelAndFallback() {
        val attempts = listOf(Attempt(Provider.CLAUDE, Outcome.RATE_LIMIT, "Claude is rate limited"))
        viewModel.send("Hello")

        router.answer(RouteResult.Answered("Hi there", Provider.CHATGPT, "gpt-test", attempts))

        assertEquals(ChatItem.Answer(1, "Hi there", Provider.CHATGPT, "gpt-test", attempts), state.items.last())
        assertFalse(state.sending)
    }

    @Test
    fun messageIsTrimmedAndBlankIsIgnored() {
        viewModel.send("   ")
        viewModel.send("")
        assertTrue(state.items.isEmpty())
        assertTrue(router.calls.isEmpty())

        viewModel.send("  Hello \n")
        assertEquals(listOf(ChatItem.User(0, "Hello")), state.items)
    }

    @Test
    fun sendingWhileACallRunsIsIgnored() {
        viewModel.send("First")
        viewModel.send("Second")

        assertEquals(1, state.items.size)
        assertEquals(1, router.calls.size)
    }

    @Test
    fun laterMessageSendsTheWholeConversation() {
        viewModel.send("First")
        router.answer(answered("One"))
        viewModel.send("Second")

        assertEquals(listOf(user("First"), assistant("One"), user("Second")), router.calls.last().conversation)
    }

    @Test
    fun manualPickIsPassedToTheRouterAndAutoClearsIt() {
        viewModel.pick(Provider.DEEPSEEK)
        assertEquals(Provider.DEEPSEEK, state.pick)
        viewModel.send("First")
        router.answer(answered("One"))

        viewModel.pick(null)
        viewModel.send("Second")

        assertEquals(listOf(Provider.DEEPSEEK, null), router.calls.map { it.pick })
    }

    @Test
    fun noKeysGivesTheNeedsKeyProblem() {
        viewModel.send("Hello")
        router.answer(RouteResult.NeedsKey)

        assertEquals(Problem(1, Problem.Kind.NEEDS_KEY), state.items.last())
        assertFalse(state.sending)
    }

    @Test
    fun allFailedKeepsEveryAttempt() {
        val attempts = listOf(
            Attempt(Provider.CHATGPT, Outcome.SERVER, "ChatGPT had a server problem (HTTP 500)"),
            Attempt(Provider.CLAUDE, Outcome.NO_KEY, "Claude has no API key"),
            Attempt(Provider.DEEPSEEK, Outcome.CAP_REACHED, "DeepSeek reached today's spending cap"),
        )
        viewModel.send("Hello")
        router.answer(RouteResult.AllFailed(attempts))

        assertEquals(Problem(1, Problem.Kind.ALL_FAILED, attempts), state.items.last())
    }

    @Test
    fun unexpectedErrorBecomesAProblemRow() {
        viewModel.send("Hello")
        router.fail(IllegalStateException("store broke"))

        assertEquals(Problem(1, Problem.Kind.UNEXPECTED), state.items.last())
        assertFalse(state.sending)
    }

    @Test
    fun retryAsksAgainForTheSameConversation() {
        viewModel.send("Hello")
        router.answer(RouteResult.NeedsKey)

        viewModel.retry()

        assertEquals(listOf(ChatItem.User(0, "Hello")), state.items)
        assertTrue(state.sending)
        assertEquals(listOf(user("Hello")), router.calls.last().conversation)
        assertEquals(2, router.calls.size)

        router.answer(answered("Hi"))
        assertEquals(listOf("Hello", "Hi"), texts())
    }

    @Test
    fun retryDoesNothingWithoutAProblem() {
        viewModel.retry()
        viewModel.send("Hello")
        viewModel.retry()
        router.answer(answered("Hi"))
        viewModel.retry()

        assertEquals(1, router.calls.size)
        assertEquals(listOf("Hello", "Hi"), texts())
    }

    @Test
    fun newMessageAfterAProblemReplacesTheProblemRow() {
        viewModel.send("First")
        router.answer(RouteResult.NeedsKey)

        viewModel.send("Second")

        assertEquals(listOf("First", "Second"), texts())
        assertEquals(listOf(user("First"), user("Second")), router.calls.last().conversation)
    }

    @Test
    fun stopCancelsTheCallAndOffersRetry() {
        viewModel.send("Hello")

        viewModel.stop()

        assertEquals(1, router.cancelled)
        assertFalse(state.sending)
        assertEquals(Problem(1, Problem.Kind.STOPPED), state.items.last())
        assertEquals(1, router.calls.size)

        viewModel.retry()
        assertEquals(2, router.calls.size)
    }

    @Test
    fun stopDoesNothingWhenNoCallRuns() {
        viewModel.stop()
        viewModel.send("Hello")
        router.answer(answered("Hi"))
        viewModel.stop()

        assertEquals(listOf("Hello", "Hi"), texts())
    }

    @Test
    fun newChatClearsTheConversationCancelsTheCallAndKeepsThePick() {
        viewModel.pick(Provider.CLAUDE)
        viewModel.send("First")
        router.answer(answered("One"))
        viewModel.send("Second")

        viewModel.newChat()

        assertTrue(state.items.isEmpty())
        assertFalse(state.sending)
        assertEquals(1, router.cancelled)
        assertEquals(Provider.CLAUDE, state.pick)

        viewModel.send("Fresh")
        assertEquals(listOf(user("Fresh")), router.calls.last().conversation)
    }

    @Test
    fun todaysSpendFollowsTheStore() {
        assertEquals(0L, state.spentTodayMicros)

        spentToday.value = 1_234_567L

        assertEquals(1_234_567L, state.spentTodayMicros)
    }

    @Test
    fun clearingTheViewModelCancelsARunningCall() {
        val store = ViewModelStore()
        val factory = object : ViewModelProvider.Factory {
            @Suppress("UNCHECKED_CAST")
            override fun <T : ViewModel> create(modelClass: Class<T>): T = ChatViewModel(router, spentToday) as T
        }
        ViewModelProvider(store, factory)[ChatViewModel::class.java].send("Hello")

        store.clear()

        assertEquals(1, router.cancelled)
    }

    private fun texts(): List<String> = state.items.map {
        when (it) {
            is ChatItem.User -> it.text
            is ChatItem.Answer -> it.text
            is Problem -> it.kind.name
        }
    }

    private fun user(text: String) = ChatMessage(Role.USER, text)

    private fun assistant(text: String) = ChatMessage(Role.ASSISTANT, text)

    private fun answered(text: String) = RouteResult.Answered(text, Provider.CHATGPT, "gpt-test", emptyList())

    private data class Call(val conversation: List<ChatMessage>, val pick: Provider?)

    /** Each call waits until the test answers it. */
    private class FakeRouter : ChatRouter {
        val calls = mutableListOf<Call>()
        var cancelled = 0
        private var pending = CompletableDeferred<RouteResult>()

        override suspend fun send(conversation: List<ChatMessage>, pick: Provider?): RouteResult {
            calls += Call(conversation, pick)
            pending = CompletableDeferred()
            try {
                return pending.await()
            } catch (e: CancellationException) {
                cancelled++
                throw e
            }
        }

        fun answer(result: RouteResult) {
            pending.complete(result)
        }

        fun fail(error: Exception) {
            pending.completeExceptionally(error)
        }
    }
}
