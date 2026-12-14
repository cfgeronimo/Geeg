package app.geeg.ui.settings

import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import app.geeg.TestDataStore
import app.geeg.providers.Provider
import app.geeg.ui.theme.GeegTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** The Settings screen with a real view model over temporary stores and the fake cipher. */
@RunWith(RobolectricTestRunner::class)
class SettingsScreenTest {

    @get:Rule(order = 0)
    val settingsData = TestDataStore()

    @get:Rule(order = 1)
    val spendData = TestDataStore()

    @get:Rule(order = 2)
    val compose = createAndroidComposeRule<ComponentActivity>()

    private lateinit var viewModel: SettingsViewModel
    private var backs = 0

    private fun show() {
        viewModel = settingsViewModelFor(settingsData, spendData)
        compose.setContent { GeegTheme { SettingsRoute(viewModel, onBack = { backs++ }) } }
        waitForText("No key")
    }

    private fun waitForText(text: String, count: Int = 1) {
        compose.waitUntil(timeoutMillis = 10_000) {
            compose.onAllNodesWithText(text).fetchSemanticsNodes().size >= count
        }
    }

    @Test
    fun savingAKeyShowsKeySavedAndNeverShowsTheKey() {
        show()
        val key = "sk-test-SECRET-123"

        compose.onNodeWithText("Claude API key").performTextInput(key)
        compose.onAllNodesWithText("Save key")[0].performScrollTo().performClick()
        waitForText("Key saved")

        compose.onAllNodesWithText(key, substring = true).assertCountEquals(0)
        assertEquals(KeyStatus.SAVED, viewModel.state.value.cards.first { it.provider == Provider.CLAUDE }.keyStatus)
        compose.onAllNodesWithText("Remove key")[0].assertIsEnabled()
    }

    @Test
    fun removingAKeyShowsNoKeyAgain() {
        show()
        compose.onNodeWithText("ChatGPT API key").performTextInput("sk-other")
        compose.onAllNodesWithText("Save key")[1].performScrollTo().performClick()
        waitForText("Key saved")

        compose.onAllNodesWithText("Remove key")[1].performScrollTo().performClick()
        waitForText("No key", count = 3)
        compose.onAllNodesWithText("Remove key")[1].assertIsNotEnabled()
    }

    @Test
    fun aBlankCapShowsPlainErrorTextAndIsNotSaved() {
        show()
        val cap = compose.onNodeWithText("DeepSeek daily cap (USD)")
        cap.performScrollTo().performTextClearance()
        compose.onNodeWithText("Save DeepSeek settings").performScrollTo().performClick()

        compose.onNodeWithText("Enter an amount like 1.50 (0 or more, no $ sign).").assertIsDisplayed()
        assertEquals(1_000_000L, viewModel.state.value.cards.first { it.provider == Provider.DEEPSEEK }.saved.dailyCapMicros)
    }

    @Test
    fun theWindowIsSecureWhileSettingsIsShown() {
        show()
        val flags = compose.activity.window.attributes.flags
        assertTrue(flags and WindowManager.LayoutParams.FLAG_SECURE != 0)
    }
}
