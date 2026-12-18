package app.geeg.ui.dot

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import app.geeg.agent.BrainModel
import app.geeg.agent.BrainProvider
import app.geeg.agent.BrainSetup
import app.geeg.agent.CloudBrain
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * The Brain pages from the outside (cfg, Dec 18: "get all the free models with usage limits ...
 * connected and ready to go and I'll just swap through them"): what is on them and what a tap does.
 */
@RunWith(RobolectricTestRunner::class)
class DotBrainTest {

    @get:Rule
    val compose = createComposeRule()

    private val accent = DotColors.accent(0)

    /** A key for Google, the no-account service allowed, and Kilo picked with a model of cfg's own. */
    private val state = BrainSetup.State(
        on = true, keyless = true, saved = setOf(BrainProvider.GOOGLE),
        picked = BrainProvider.KILO, models = mapOf(BrainProvider.KILO to "stealth/glyph-cluster"),
    )

    private fun has(text: String) = compose.onAllNodesWithText(text, substring = true).fetchSemanticsNodes().isNotEmpty()

    @Test
    fun thePageShowsWhatIsInUseAndEveryServiceAndATapSwaps() {
        val picked = mutableListOf<BrainProvider?>()
        val opened = mutableListOf<BrainProvider>()
        val live = BrainLive(health = mapOf(BrainProvider.KILO to CloudBrain.Health(0, true, "answered in 1.1 s", "stealth/glyph-cluster")))
        compose.setContent {
            DotTheme(accent) {
                DotBrain(state, live, onBack = {}, onSwitch = {}, onKeyless = {}, onPick = { picked += it }, onService = { opened += it })
            }
        }
        listOf("Cloud brain", "In use", "Automatic", "Free with a key", "Free, no account", "Paid, with your own key").forEach { assertTrue(it, has(it)) }
        // Every service is on the page.
        BrainProvider.entries.forEach { assertTrue(it.name, has(it.label.substringBefore(','))) }
        // The one in use says which model answers and how it last went.
        assertTrue(has("stealth/glyph-cluster"))
        assertTrue(has("Kilo answered in 1.1 s."))
        // A service that bills says so before it is picked.
        assertTrue(has("Never used unless you pick one above."))

        // One tap swaps: the ready ones are in the list, a tap on one takes it, a tap on Automatic gives it back.
        compose.onNodeWithText("Google").performScrollTo().performClick()
        compose.onNodeWithText("Automatic").performScrollTo().performClick()
        assertEquals(listOf(BrainProvider.GOOGLE, null), picked)
        // A service's row opens its page.
        compose.onNodeWithText("Claude").performScrollTo().performClick()
        compose.onNodeWithText("Groq").performScrollTo().performClick()
        assertEquals(listOf(BrainProvider.CLAUDE, BrainProvider.GROQ), opened)
    }

    @Test
    fun aServiceThatIsNotReadyIsNotAmongTheOnesToSwapTo() {
        compose.setContent {
            DotTheme(accent) { DotBrain(BrainSetup.State(on = true), BrainLive(), onBack = {}, onSwitch = {}, onKeyless = {}, onPick = {}, onService = {}) }
        }
        assertTrue(has("None is ready yet"))
        // Each is listed once, as a service to set up, and nowhere as one to swap to.
        assertEquals(1, compose.onAllNodesWithText("Google").fetchSemanticsNodes().size)
        assertEquals(1, compose.onAllNodesWithText("Kilo").fetchSemanticsNodes().size)
    }

    @Test
    fun aServicesPageHasATestAndItsModelsAndATapPicksOne() {
        val did = mutableListOf<String>()
        val live = BrainLive(
            models = mapOf(
                BrainProvider.KILO to listOf(
                    BrainModel("nvidia/nemotron-3-ultra-550b-a55b:free", "NVIDIA: Nemotron 3 Ultra (free)", trains = true),
                    BrainModel("stealth/glyph-cluster", "Glyph Cluster", trains = false),
                    BrainModel("upstage/solar-mini-4-5-free", "Solar Mini 4.5", trains = true),
                ),
            ),
            health = mapOf(BrainProvider.KILO to CloudBrain.Health(0, true, "answered in 0.8 s", "nvidia/nemotron-3-ultra-550b-a55b:free")),
        )
        compose.setContent {
            DotTheme(accent) {
                DotBrainService(
                    BrainProvider.KILO, state.copy(picked = null), live, onBack = {},
                    onKey = { _, _ -> }, onKeyless = {}, onPick = { did += "pick ${it?.name}" }, onModel = { p, id -> did += "model ${p.name} $id" },
                    onTest = { did += "test ${it.name}" }, onListModels = { did += "list ${it.name}" }, onOpenLink = {},
                )
            }
        }
        assertTrue(has("Free, no account"))
        assertTrue(has("Every free model on it may learn from what is sent."))
        assertTrue(has("Kilo answered in 0.8 s."))
        assertTrue(has("May learn from what is sent"))
        compose.onNodeWithText("Use Kilo").performScrollTo().performClick()
        compose.onNodeWithText("Test it").performScrollTo().performClick()
        compose.onNodeWithText("upstage/solar-mini-4-5-free").performScrollTo().performClick()
        compose.onNodeWithText("Its usual one").performScrollTo().performClick()
        // Its models were asked for as the page opened.
        assertEquals(listOf("list KILO", "pick KILO", "test KILO", "model KILO upstage/solar-mini-4-5-free", "model KILO null"), did)
    }

    @Test
    fun aServiceWithoutItsKeyAsksForOneAndClaudeSaysWhyThereIsNoSignIn() {
        val keys = mutableListOf<Pair<BrainProvider, String>>()
        val listed = mutableListOf<BrainProvider>()
        compose.setContent {
            DotTheme(accent) {
                DotBrainService(
                    BrainProvider.CLAUDE, state, BrainLive(), onBack = {},
                    onKey = { p, key -> keys += p to key }, onKeyless = {}, onPick = {}, onModel = { _, _ -> }, onTest = {}, onListModels = { listed += it }, onOpenLink = {},
                )
            }
        }
        assertTrue(has("Signing in with a Claude subscription is not possible here"))
        assertTrue(has("Paid per request from an Anthropic API account"))
        assertTrue(has("No key yet."))
        // Nothing to test or pick before there is a key, and nothing is asked of the service.
        compose.onNodeWithText("Test it").assertDoesNotExist()
        compose.onNodeWithText("Use Claude").assertDoesNotExist()
        assertTrue(listed.isEmpty())

        compose.onNodeWithText("Paste a key").performClick()
        compose.onNodeWithText("Claude key").assertIsDisplayed()
        compose.onNode(hasSetTextAction()).performTextInput("sk-ant-test")
        compose.onNodeWithText("Save").performClick()
        assertEquals(listOf(BrainProvider.CLAUDE to "sk-ant-test"), keys)
    }

    @Test
    fun aSavedKeyCanBeRemovedAndAServiceWithNoListShowsTheModelsItGivesAway() {
        val keys = mutableListOf<Pair<BrainProvider, String>>()
        val listed = mutableListOf<BrainProvider>()
        compose.setContent {
            DotTheme(accent) {
                DotBrainService(
                    BrainProvider.CLOUDFLARE, state.copy(saved = setOf(BrainProvider.CLOUDFLARE), picked = BrainProvider.CLOUDFLARE), BrainLive(), onBack = {},
                    onKey = { p, key -> keys += p to key }, onKeyless = {}, onPick = {}, onModel = { _, _ -> }, onTest = {}, onListModels = { listed += it }, onOpenLink = {},
                )
            }
        }
        assertTrue(has("A key is saved"))
        // Its key is two things; the page says how it is written.
        assertTrue(has("your account ID, then an API token"))
        assertTrue(has("In use"))
        assertTrue(has("@cf/qwen/qwen3.8-27b"))
        assertTrue(listed.isEmpty())
        compose.onNodeWithText("Remove").performClick()
        assertEquals(listOf(BrainProvider.CLOUDFLARE to ""), keys)
    }
}
