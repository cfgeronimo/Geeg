package app.geeg.farm

import android.os.Build
import androidx.test.core.app.ActivityScenario
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import app.geeg.BuildConfig
import app.geeg.Farm
import app.geeg.GeegApplication
import app.geeg.MainActivity
import app.geeg.laptop.LaptopLink
import app.geeg.tools.SelfCheck
import app.geeg.tools.ToolRules
import androidx.lifecycle.Lifecycle
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Smoke tests for the worker-phone test farm (finish plan step 8). Each test stands alone, so
 * `am instrument -e numShards N -e shardIndex i` can split them across phones. They use made-up
 * data only and never the live laptop port.
 */
@RunWith(AndroidJUnit4::class)
class FarmSmokeTest {
    private val app get() = ApplicationProvider.getApplicationContext<GeegApplication>()

    /**
     * The app's parts are built once here, off the screen's clock. On a slow phone (OnePlus 5,
     * Android 9) the first build took so long that a screen test timed out; a second try passed in 2 s.
     */
    @org.junit.Before fun buildTheAppFirst() {
        app.container.memory.all()
    }

    @Test fun thisIsTheFarmBuildWithItsOwnPackage() {
        assertTrue(BuildConfig.FARM)
        assertEquals("app.geeg.test", app.packageName)
    }

    @Test fun theFarmNeverRunsOnTheLivePhone() {
        assertFalse("the N30 is never a test device", Farm.isLivePhone(Build.MODEL))
        assertTrue(Farm.isLivePhone("CPH2513"))
    }

    @Test fun theLaptopLinkPointsAtTheSandboxNotTheLiveService() {
        assertFalse(LaptopLink.DEFAULT_URL, LaptopLink.DEFAULT_URL.endsWith(":8770"))
        assertTrue(LaptopLink.DEFAULT_URL.endsWith(":" + BuildConfig.LAPTOP_PORT))
    }

    @Test fun memoryStartsWithTheMadeUpSeedAndFindsIt() {
        val memory = app.container.memory
        val hits = memory.search("test garage code", 3)
        assertTrue(hits.toString(), hits.any { it.text.contains("4421") })
    }

    @Test fun memoryHoldsOnlyTheMadeUpSeedAndNoStarterPackIsPacked() {
        // Nothing about a real person: only Farm.SEED (plus whatever a replay case saved itself).
        val seed = Farm.SEED.map { it.second }.toSet()
        val texts = app.container.memory.all().map { it.text }
        assertTrue(texts.toString(), texts.containsAll(seed))
        assertTrue("items from the starter pack: " + texts.filter { it !in seed }, app.container.memory.all().none { it.source == "seed" })
        val packed = app.assets.list("mind").orEmpty().filter { it.startsWith("seed") }
        assertTrue("seed files in the farm APK: $packed", packed.isEmpty())
    }

    @Test fun commandsReachTheirToolsThroughTheRuleTable() {
        val rules = ToolRules()
        assertEquals("calc.eval", rules.matches("what's 12 times 7").firstOrNull()?.tool)
        assertEquals("time.date_math", rules.matches("what day is 45 days from now").firstOrNull()?.tool)
        assertEquals("text.count", rules.matches("how many r's are in strawberry").firstOrNull()?.tool)
    }

    @Test fun wrongSumsAreCorrected() {
        assertEquals("12 x 7 = 84", SelfCheck.fix("12 x 7 = 74").first)
    }

    @Test fun theMainScreenOpens() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            assertEquals(Lifecycle.State.RESUMED, scenario.state)
        }
    }

    @Test fun theMainScreenSurvivesBeingRecreated() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            scenario.recreate()
            assertEquals(Lifecycle.State.RESUMED, scenario.state)
        }
    }

    /**
     * Only with a sandbox token: `am instrument -e farmToken <phone_token from sandbox.json>`.
     * The token is made up per sandbox folder; the live one in C:\Geeg\laptop.json is never used.
     */
    @Test fun theSandboxTokenIsKeptAndTheLinkPointsAtTheSandbox() {
        val token = androidx.test.platform.app.InstrumentationRegistry.getArguments().getString("farmToken")
        org.junit.Assume.assumeTrue("no farmToken argument", !token.isNullOrBlank())
        val links = app.container.laptopLinks
        assertTrue(links.set(LaptopLink.DEFAULT_URL, token!!))
        assertTrue(links.get()!!.url.endsWith(":" + BuildConfig.LAPTOP_PORT))
    }
}
