package app.geeg.ui.settings

import androidx.test.core.app.ApplicationProvider
import app.geeg.TestDataStore
import app.geeg.keys.ApiKeyStore
import app.geeg.keys.FakeCipher
import app.geeg.settings.SettingsStore
import app.geeg.spend.SpendStore
import java.time.Clock
import kotlinx.coroutines.Dispatchers

/** A real Settings view model on temporary files, with the fake cipher. */
fun settingsViewModelFor(settingsData: TestDataStore, spendData: TestDataStore) = SettingsViewModel(
    keys = ApiKeyStore(ApplicationProvider.getApplicationContext(), FakeCipher()),
    settings = SettingsStore(settingsData.dataStore),
    spend = SpendStore(spendData.dataStore, Clock.systemDefaultZone()),
    io = Dispatchers.IO,
)
