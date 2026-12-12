package app.geeg

import android.content.Context
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.preferencesDataStoreFile
import app.geeg.keys.ApiKeyStore
import app.geeg.keys.KeystoreCipher
import app.geeg.keys.SecretCipher
import app.geeg.providers.ChatGptClient
import app.geeg.providers.ClaudeClient
import app.geeg.providers.DeepSeekClient
import app.geeg.providers.Provider
import app.geeg.router.GuardedSpend
import app.geeg.router.ModelRouter
import app.geeg.router.StoredKeys
import app.geeg.router.StoredModels
import app.geeg.settings.SettingsStore
import app.geeg.spend.SpendGuard
import app.geeg.spend.SpendStore
import java.time.Clock

/** The app's long-lived objects, built once by hand. [cipher] is replaceable for JVM tests. */
class AppContainer(context: Context, cipher: SecretCipher = KeystoreCipher()) {

    private val appContext = context.applicationContext

    val apiKeyStore = ApiKeyStore(appContext, cipher)

    val settingsStore = SettingsStore(
        PreferenceDataStoreFactory.create { appContext.preferencesDataStoreFile("geeg_settings") },
    )

    val spendStore = SpendStore(
        PreferenceDataStoreFactory.create { appContext.preferencesDataStoreFile("geeg_spend") },
        Clock.systemDefaultZone(),
    )

    val router = ModelRouter(
        clients = mapOf(
            Provider.CLAUDE to ClaudeClient(),
            Provider.CHATGPT to ChatGptClient(),
            Provider.DEEPSEEK to DeepSeekClient(),
        ),
        keys = StoredKeys(apiKeyStore),
        models = StoredModels(settingsStore),
        spend = GuardedSpend(SpendGuard(settingsStore, spendStore)),
    )
}
