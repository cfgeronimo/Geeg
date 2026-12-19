package app.geeg.ui.dot

import android.graphics.Bitmap
import android.graphics.Canvas
import androidx.activity.ComponentActivity
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import app.geeg.agent.BrainModel
import app.geeg.agent.BrainProvider
import app.geeg.agent.BrainSetup
import app.geeg.agent.CloudBrain
import app.geeg.dot.DotJob
import app.geeg.ui.dot.DotThread.Row
import java.io.File
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Pictures of Geegee's screens, drawn on the laptop at the N30's size (1080 x 2400 at its display
 * setting), for looking at a layout without taking the phone. Not part of a normal test run: it
 * only runs with GEEGEE_SHOTS=1 in the environment, and writes PNG files to app/build/shots/.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(qualifiers = "w423dp-h941dp-420dpi")
class DotShots {

    @get:Rule
    val compose = createAndroidComposeRule<ComponentActivity>()

    private val accent = DotColors.accent(0)

    @Before
    fun only() {
        assumeTrue("set GEEGEE_SHOTS=1 to draw the screens", System.getenv("GEEGEE_SHOTS") == "1")
    }

    /** The whole window, drawn straight onto a bitmap (the test library's own capture waits for a frame that never comes here). */
    private fun save(name: String) {
        compose.waitForIdle()
        val view = compose.activity.window.decorView
        val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        compose.runOnUiThread { view.draw(Canvas(bitmap)) }
        val dir = File("build/shots").apply { mkdirs() }
        File(dir, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    private val state = BrainSetup.State(
        on = true, keyless = true, saved = setOf(BrainProvider.PLAN, BrainProvider.GOOGLE, BrainProvider.GROQ),
        picked = BrainProvider.KILO, models = mapOf(BrainProvider.KILO to "stealth/glyph-cluster"),
    )
    private val live = BrainLive(
        health = mapOf(
            BrainProvider.KILO to CloudBrain.Health(0, true, "answered in 1.1 s", "stealth/glyph-cluster"),
            BrainProvider.GOOGLE to CloudBrain.Health(0, false, "is out of its allowance", "gemini-helium"),
        ),
        models = mapOf(
            BrainProvider.KILO to listOf(
                BrainModel("nvidia/nemotron-3-ultra-550b-a55b:free", "NVIDIA: Nemotron 3 Ultra (free)", trains = true),
                BrainModel("stealth/glyph-cluster", "Glyph Cluster", trains = true),
                BrainModel("nvidia/nemotron-3.5-super-vl:free", "NVIDIA: Nemotron 3.5 Super VL (free)", trains = true),
                BrainModel("kilo-auto/free", "Kilo Auto Free", trains = true),
                BrainModel("recursive/flint-v1.1:free", "Recursive: Flint 1.1 (free)", trains = true),
                BrainModel("upstage/solar-mini-4-5-free", "Upstage: Solar Mini 4.5", trains = true),
            ),
        ),
    )

    @Test
    fun theBrainPage() {
        compose.setContent { DotTheme(accent) { DotBrain(state, live, onBack = {}, onSwitch = {}, onKeyless = {}, onPick = {}, onService = {}) } }
        save("brain-1-top")
        compose.onNodeWithText("Cohere").performScrollTo()
        save("brain-2-services")
        compose.onNodeWithText("Claude").performScrollTo()
        save("brain-3-paid")
    }

    @Test
    fun hisClaudePlan() {
        val linked = state.copy(picked = BrainProvider.PLAN)
        val plan = live.copy(
            health = mapOf(BrainProvider.PLAN to CloudBrain.Health(0, true, "answered in 2.1 s", "claude-haiku-5-5")),
            homeLine = mapOf(BrainProvider.PLAN to "Signed in with your Claude plan. This week's usage is at 58%. Fable 5.2's own limit on your plan is at 85%, so Geegee leaves it to your builds for now."),
            homeAt = mapOf(BrainProvider.PLAN to listOf("192.168.1.30:8780")),
            models = mapOf(
                BrainProvider.PLAN to listOf(
                    BrainModel("claude-sonnet-5-5", "Sonnet 5.5"), BrainModel("claude-opus-5-5", "Opus 5.5"),
                    BrainModel("claude-haiku-5-5", "Haiku 5.5"), BrainModel("claude-fable-5-2", "Fable 5.2"),
                ),
            ),
        )
        compose.setContent {
            DotTheme(accent) {
                DotBrainService(BrainProvider.PLAN, linked, plan, onBack = {}, onKey = { _, _ -> }, onKeyless = {}, onPick = {}, onModel = { _, _ -> }, onTest = {}, onListModels = {}, onOpenLink = {})
            }
        }
        save("service-plan-linked")
        compose.onNodeWithText("claude-fable-5-2").performScrollTo()
        save("service-plan-models")
    }

    @Test
    fun aServiceThatIsReady() {
        compose.setContent {
            DotTheme(accent) {
                DotBrainService(BrainProvider.KILO, state, live, onBack = {}, onKey = { _, _ -> }, onKeyless = {}, onPick = {}, onModel = { _, _ -> }, onTest = {}, onListModels = {}, onOpenLink = {})
            }
        }
        save("service-kilo")
    }

    @Test
    fun aServiceWithASavedKeyAndOneWithout() {
        compose.setContent {
            DotTheme(accent) {
                DotBrainService(BrainProvider.GOOGLE, state, live, onBack = {}, onKey = { _, _ -> }, onKeyless = {}, onPick = {}, onModel = { _, _ -> }, onTest = {}, onListModels = {}, onOpenLink = {})
            }
        }
        save("service-google-saved")
    }

    @Test
    fun claudeWithoutAKey() {
        compose.setContent {
            DotTheme(accent) {
                DotBrainService(BrainProvider.CLAUDE, state, live, onBack = {}, onKey = { _, _ -> }, onKeyless = {}, onPick = {}, onModel = { _, _ -> }, onTest = {}, onListModels = {}, onOpenLink = {})
            }
        }
        save("service-claude-nokey")
    }

    private val answer = """
        Get the Moto G Power (2026) at $199. It has 8 GB of memory, the most at this price, and its bootloader unlocks through Motorola's own site, which your swarm needs for Magisk [1][2].

        Why it fits the swarm: each worker runs a 2B to 4B model in llama-server, and that wants at least 6 GB free. The G Power leaves about 5.5 GB after Android, enough for a 4B model at Q4 [1]. Its 5,000 mAh battery and 30 W charging suit a phone that stays plugged in [3].

        Two other options:
        - Samsung Galaxy A17 5G, $179: a better screen, but 6 GB of memory and a bootloader that is locked on US carrier models [2].
        - OnePlus Nord N30 SE, $149: the cheapest that unlocks, 6 GB; fine for a 2B model, tight for 4B [4].

        What I could not confirm: whether the 2026 G Power's unlock code is still issued for the T-Mobile variant.

        Sources:
        [1] Moto G Power (2026) review — https://www.example-reviews.com/moto-g-power-2026
        [2] Best budget phones for tinkering — https://www.example-phones.com/best-budget-unlockable
        [3] Motorola's page — https://www.motorola.com/us/moto-g-power
        [4] OnePlus Nord N30 SE specs — https://www.example-specs.com/oneplus-nord-n30-se
    """.trimIndent()

    @Test
    fun theThreadWithAWholeResult() {
        val job = DotJob(
            "p1", "find me the best budget phone for my phone swarm that unlocks and has enough memory for a 4B model", DotJob.State.DONE,
            text = answer, startedAt = 0, link = "https://www.motorola.com/us/moto-g-power", by = "nvidia/nemotron-3-ultra-550b-a55b:free at Kilo",
        )
        compose.setContent {
            DotTheme(accent) {
                DotScreen(
                    rows = listOf(
                        Row.Time("Today 3:10 PM"),
                        Row.Mine(1, "find me the best budget phone for my phone swarm that unlocks and has enough memory for a 4B model", seen = true),
                        Row.Theirs(2, "On it. I'll tell you when it's back.", null),
                        Row.Theirs(3, app.geeg.dot.Conductor.done(job.copy(spoken = "Get the Moto G Power. It has the most memory for the money.")), job),
                    ),
                    mood = DotThread.Mood.IDLE, status = "Active", accent = accent, name = "Geegee",
                )
            }
        }
        save("thread-result")
    }

    @Test
    fun theThreadWhileAJobRunsAndAQuestionWaits() {
        compose.setContent {
            DotTheme(accent) {
                DotScreen(
                    rows = listOf(
                        Row.Time("Today 3:10 PM"),
                        Row.Mine(1, "which brain are you using", seen = true),
                        Row.Theirs(2, "Larger jobs go to Kilo, model stealth/glyph-cluster. Talking stays with the phone's own model.", null),
                        Row.Mine(3, "open Chrome and search for the best cheap phones, then open the first review and tell me what it recommends", seen = true),
                        Row.Working("Step 3: typed \"best cheap phones\" into \"Search or type URL\""),
                    ),
                    mood = DotThread.Mood.ASKING,
                    status = "Open Chrome and search for the best cheap phones, then open the first review and tell me what it…",
                    accent = accent, name = "Geegee",
                    ask = DotAsk(
                        "Allow Geegee to do this?",
                        "Tap \"Place order\" in Chrome? That would buy the Moto G Power (2026), 8 GB, for $199.00 with the card ending in 4242, shipped to your saved address by Friday.",
                        "p2",
                    ),
                )
            }
        }
        save("thread-working")
    }
}
