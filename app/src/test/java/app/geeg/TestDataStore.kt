package app.geeg

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.junit.rules.TemporaryFolder

/** A real Preferences DataStore on a temporary file, closed after each test. */
class TestDataStore : TemporaryFolder() {
    private val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())

    val file: File by lazy { File(root, "test.preferences_pb") }

    val dataStore: DataStore<Preferences> by lazy {
        PreferenceDataStoreFactory.create(scope = scope) { file }
    }

    override fun after() {
        scope.cancel()
        super.after()
    }
}
