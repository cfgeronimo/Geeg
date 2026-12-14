package app.geeg.ui

import android.content.Context
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import androidx.test.core.app.ApplicationProvider
import app.geeg.AppContainer
import app.geeg.TestDataStore
import app.geeg.keys.FakeCipher
import app.geeg.providers.Provider
import app.geeg.router.Attempt
import app.geeg.router.Attempt.Outcome
import app.geeg.router.RouteResult
import app.geeg.ui.chat.ChatViewModel
import app.geeg.ui.settings.SettingsViewModel
import app.geeg.ui.settings.settingsViewModelFor
import kotlinx.coroutines.flow.flowOf
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** The app from the outside: chat, the view model and navigation together. */
@RunWith(RobolectricTestRunner::class)
class GeegAppTest {

    @get:Rule
    val compose = createComposeRule()

    @get:Rule
    val settingsData = TestDataStore()

    @get:Rule
    val spendData = TestDataStore()

    private fun settingsFactory() = viewModelFactory {
        initializer { settingsViewModelFor(settingsData, spendData) }
    }

    @Test
    fun withNoKeysSendingAsksForAKeyAndTheButtonOpensSettings() {
        val context: Context = ApplicationProvider.getApplicationContext()
        val container = AppContainer(context, FakeCipher())
        compose.setContent { GeegApp(ChatViewModel.factory(container), SettingsViewModel.factory(container)) }

        send("Hello")
        waitForText("Add an API key in Settings")
        compose.onNodeWithText("Open Settings").performClick()

        compose.onNodeWithText("Settings").assertIsDisplayed()
        compose.onNodeWithText("Add an API key in Settings").assertDoesNotExist()

        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Hello").assertIsDisplayed()
        compose.onNodeWithText("Add an API key in Settings").assertIsDisplayed()
    }

    @Test
    fun replyFromAFakeRouterRendersWithItsCaption() {
        val attempts = listOf(Attempt(Provider.CLAUDE, Outcome.RATE_LIMIT, "Claude is rate limited"))
        val factory = viewModelFactory {
            initializer {
                ChatViewModel(
                    router = { _, _ -> RouteResult.Answered("Monday first.", Provider.CHATGPT, "gpt-test", attempts) },
                    spentTodayMicros = flowOf(120_000L),
                )
            }
        }
        compose.setContent { GeegApp(factory, settingsFactory()) }

        send("Plan my week")
        waitForText("Monday first.")

        compose.onNodeWithText("Plan my week").assertIsDisplayed()
        compose.onNodeWithText("Claude failed (rate limit) — answered by ChatGPT · gpt-test").assertIsDisplayed()
        compose.onNodeWithText("$0.12 today").assertIsDisplayed()
    }

    @Test
    fun settingsIconOpensSettingsAndBackReturnsToTheChat() {
        val factory = viewModelFactory {
            initializer { ChatViewModel(router = { _, _ -> RouteResult.NeedsKey }, spentTodayMicros = flowOf(0L)) }
        }
        compose.setContent { GeegApp(factory, settingsFactory()) }

        compose.onNodeWithContentDescription("Settings").performClick()
        compose.onNodeWithContentDescription("Back").assertIsDisplayed().performClick()

        compose.onNodeWithText("How can I help?").assertIsDisplayed()
    }

    private fun send(text: String) {
        compose.onNode(hasSetTextAction()).performTextInput(text)
        compose.onNodeWithContentDescription("Send").performClick()
    }

    private fun waitForText(text: String) {
        compose.waitUntil(timeoutMillis = 10_000) {
            compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
        }
    }
}
