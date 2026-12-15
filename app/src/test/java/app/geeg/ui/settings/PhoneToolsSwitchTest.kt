package app.geeg.ui.settings

import androidx.test.core.app.ApplicationProvider
import app.geeg.TestDataStore
import app.geeg.assist.AssistSettingsStore
import app.geeg.keys.ApiKeyStore
import app.geeg.keys.FakeCipher
import app.geeg.settings.SettingsStore
import app.geeg.spend.SpendStore
import java.time.Clock
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.shadows.ShadowLooper

/** Decision D1: flipping "Phone tools" saves the switch, then re-applies root grants with its new value. */
@RunWith(RobolectricTestRunner::class)
class PhoneToolsSwitchTest {
    @get:Rule(order = 0) val settingsData = TestDataStore()
    @get:Rule(order = 1) val spendData = TestDataStore()
    @get:Rule(order = 2) val assistData = TestDataStore()

    @Test
    fun switchingSavesThenAppliesGrantsWithTheNewValue() {
        val assist = AssistSettingsStore(assistData.dataStore)
        val applied = CopyOnWriteArrayList<Boolean>()
        val vm = SettingsViewModel(
            keys = ApiKeyStore(ApplicationProvider.getApplicationContext(), FakeCipher()),
            settings = SettingsStore(settingsData.dataStore),
            spend = SpendStore(spendData.dataStore, Clock.systemDefaultZone()),
            io = Dispatchers.IO,
            assist = assist,
            onPhoneToolsChanged = { on -> applied += on },
        )

        vm.setPhoneTools(true)
        waitFor { applied.size == 1 }
        assertEquals(true, runBlocking { assist.get().phoneTools })

        vm.setPhoneTools(false)
        waitFor { applied.size == 2 }
        assertEquals(listOf(true, false), applied.toList())
        assertEquals(false, runBlocking { assist.get().phoneTools })
    }

    private fun waitFor(condition: () -> Boolean) {
        val end = System.currentTimeMillis() + 10_000
        while (!condition() && System.currentTimeMillis() < end) {
            ShadowLooper.idleMainLooper()
            Thread.sleep(10)
        }
    }
}
