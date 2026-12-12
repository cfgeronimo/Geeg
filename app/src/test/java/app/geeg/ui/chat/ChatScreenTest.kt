package app.geeg.ui.chat

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertHasClickAction
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.unit.dp
import app.geeg.providers.Provider
import app.geeg.router.Attempt
import app.geeg.router.Attempt.Outcome
import app.geeg.ui.chat.ChatItem.Problem
import app.geeg.ui.theme.GeegTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.GraphicsMode

/**
 * The chat screen on its own: what it draws for a given state, and which callbacks it calls.
 * Native graphics give real text measuring, which the wrapping test needs.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ChatScreenTest {

    @get:Rule
    val compose = createComposeRule()

    private var state by mutableStateOf(ChatUiState())
    private val events = mutableListOf<String>()

    private fun show(initial: ChatUiState = ChatUiState()) {
        state = initial
        compose.setContent {
            GeegTheme {
                ChatScreen(
                    state = state,
                    onSend = { events += "send:$it" },
                    onStop = { events += "stop" },
                    onRetry = { events += "retry" },
                    onNewChat = { events += "newChat" },
                    onPick = { events += "pick:$it" },
                    onOpenSettings = { events += "settings" },
                )
            }
        }
    }

    @Test
    fun emptyChatShowsTheGreetingAndTheTopBar() {
        show()

        compose.onNodeWithText("How can I help?").assertIsDisplayed()
        compose.onNodeWithText("Geeg").assertIsDisplayed()
        compose.onNodeWithText("$0.00 today").assertIsDisplayed()
        compose.onNodeWithContentDescription("New chat").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Send").assertIsNotEnabled()
    }

    @Test
    fun topBarShowsTodaysTotalInCents() {
        show(ChatUiState(spentTodayMicros = 1_239_999))
        compose.onNodeWithText("$1.23 today").assertIsDisplayed()
        compose.onNodeWithContentDescription("Spent today: 1.239999 US dollars").assertIsDisplayed()

        state = ChatUiState(spentTodayMicros = 74)
        compose.onNodeWithText("<$0.01 today").assertIsDisplayed()
    }

    @Test
    fun typingAndSendingPassesTheTextAndClearsTheField() {
        show()

        compose.onNode(hasSetTextAction()).performTextInput("Plan my week")
        compose.onNodeWithContentDescription("Send").assertIsEnabled().performClick()

        assertEquals(listOf("send:Plan my week"), events)
        compose.onNodeWithText("Message Geeg").assertIsDisplayed()
    }

    @Test
    fun answerShowsItsProviderAndModel() {
        show(
            ChatUiState(
                items = listOf(
                    ChatItem.User(0, "Hello"),
                    ChatItem.Answer(1, "Hi there", Provider.CLAUDE, "claude-test", emptyList()),
                ),
            ),
        )

        compose.onNodeWithText("Hello").assertIsDisplayed()
        compose.onNodeWithText("Hi there").assertIsDisplayed()
        compose.onNodeWithText("Claude · claude-test").assertIsDisplayed()
    }

    @Test
    fun answerAfterAFallbackNamesWhatHappenedFirst() {
        val attempts = listOf(
            Attempt(Provider.CLAUDE, Outcome.RATE_LIMIT, "Claude is rate limited"),
            Attempt(Provider.CHATGPT, Outcome.CAP_REACHED, "ChatGPT reached today's spending cap"),
        )
        show(
            ChatUiState(
                items = listOf(
                    ChatItem.User(0, "Hello"),
                    ChatItem.Answer(1, "Hi there", Provider.DEEPSEEK, "deepseek-test", attempts),
                ),
            ),
        )

        compose.onNodeWithText(
            "Claude failed (rate limit), ChatGPT skipped (daily cap reached) — answered by DeepSeek · deepseek-test",
        ).assertIsDisplayed()
    }

    @Test
    fun runningCallShowsTheIndicatorAndStop() {
        show(ChatUiState(items = listOf(ChatItem.User(0, "Hello")), sending = true))

        compose.onNodeWithContentDescription("Geeg is thinking").assertIsDisplayed()
        compose.onNodeWithContentDescription("Send").assertDoesNotExist()
        compose.onNodeWithContentDescription("Stop").performClick()

        assertEquals(listOf("stop"), events)
    }

    @Test
    fun noKeyProblemOffersSettingsAndRetry() {
        show(ChatUiState(items = listOf(ChatItem.User(0, "Hello"), Problem(1, Problem.Kind.NEEDS_KEY))))

        compose.onNodeWithText("Add an API key in Settings").assertIsDisplayed()
        compose.onNodeWithText("Open Settings").performClick()
        compose.onNodeWithText("Retry").performClick()

        assertEquals(listOf("settings", "retry"), events)
    }

    @Test
    fun failedProblemListsEachProviderAndOffersRetry() {
        val attempts = listOf(
            Attempt(Provider.CHATGPT, Outcome.SERVER, "ChatGPT had a server problem (HTTP 500)"),
            Attempt(Provider.CLAUDE, Outcome.NO_KEY, "Claude has no API key"),
            Attempt(Provider.DEEPSEEK, Outcome.NETWORK, "Could not reach DeepSeek"),
        )
        show(
            ChatUiState(
                items = listOf(ChatItem.User(0, "Hello"), Problem(1, Problem.Kind.ALL_FAILED, attempts)),
            ),
        )

        compose.onNodeWithText("No provider could answer").assertIsDisplayed()
        for (attempt in attempts) compose.onNodeWithText(attempt.message).assertIsDisplayed()
        compose.onNodeWithText("Open Settings").assertDoesNotExist()
        compose.onNodeWithText("Retry").performClick()

        assertEquals(listOf("retry"), events)
    }

    @Test
    fun stoppedCallOffersRetry() {
        show(ChatUiState(items = listOf(ChatItem.User(0, "Hello"), Problem(1, Problem.Kind.STOPPED))))

        compose.onNodeWithText("Stopped before an answer arrived").assertIsDisplayed()
        compose.onNodeWithText("Retry").assertHasClickAction()
    }

    @Test
    fun modelChipOffersAutoAndTheThreeProviders() {
        show()

        compose.onNodeWithContentDescription("Model: Auto. Change model").performClick()
        compose.onNodeWithText("ChatGPT").assertIsDisplayed()
        compose.onNodeWithText("DeepSeek").assertIsDisplayed()
        compose.onNodeWithText("Claude").performClick()

        assertEquals(listOf("pick:CLAUDE"), events)
        state = state.copy(pick = Provider.CLAUDE)
        compose.onNodeWithContentDescription("Model: Claude. Change model").assertIsDisplayed()
    }

    @Test
    fun topBarActionsCallBack() {
        show(ChatUiState(items = listOf(ChatItem.User(0, "Hello"))))

        compose.onNodeWithContentDescription("New chat").performClick()
        compose.onNodeWithContentDescription("Settings").performClick()

        assertEquals(listOf("newChat", "settings"), events)
    }

    @Test
    fun newestMessageIsScrolledIntoView() {
        val items = (0L until 40L).map { ChatItem.User(it, "Message number $it") }
        show(ChatUiState(items = items))

        compose.onNodeWithText("Message number 39").assertIsDisplayed()

        state = ChatUiState(
            items = items + ChatItem.Answer(40, "The newest answer", Provider.CHATGPT, "gpt-test", emptyList()),
        )
        compose.onNodeWithText("The newest answer").assertIsDisplayed()
    }

    @Test
    fun longMessageWrapsInsideTheScreen() {
        val long = "word ".repeat(400).trim()
        show(ChatUiState(items = listOf(ChatItem.User(0, long))))

        compose.onNodeWithText(long).assertIsDisplayed().assertHeightIsAtLeast(200.dp)
    }

    @Test
    fun controlsHaveFortyEightDpTouchTargets() {
        show(ChatUiState(items = listOf(ChatItem.User(0, "Hello"), Problem(1, Problem.Kind.NEEDS_KEY))))

        val controls = listOf(
            compose.onNodeWithContentDescription("New chat"),
            compose.onNodeWithContentDescription("Settings"),
            compose.onNodeWithContentDescription("Send"),
            compose.onNodeWithContentDescription("Model: Auto. Change model"),
            compose.onNodeWithText("Open Settings"),
            compose.onNodeWithText("Retry"),
        )
        for (control in controls) control.assertTouchTargetIsAtLeast48Dp()
    }

    private fun SemanticsNodeInteraction.assertTouchTargetIsAtLeast48Dp() {
        val node = fetchSemanticsNode()
        val minimum = with(node.layoutInfo.density) { 48.dp.toPx() }
        val target = node.touchBoundsInRoot
        assertTrue("touch target is $target", target.width >= minimum && target.height >= minimum)
    }
}
