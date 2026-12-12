package app.geeg.settings

import app.geeg.TestDataStore
import app.geeg.providers.Provider
import app.geeg.spend.Pricing
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Rule
import org.junit.Test

class SettingsStoreTest {

    @get:Rule
    val storage = TestDataStore()

    private val store by lazy { SettingsStore(storage.dataStore) }

    @Test
    fun claudeDefaultsAreTheGivenModelAndPrices() {
        val claude = Defaults.of(Provider.CLAUDE)

        assertEquals("claude-opus-5-5", claude.modelId)
        assertEquals(Pricing(4_000_000, 20_000_000), claude.pricing)
    }

    @Test
    fun everyProviderDefaultsToACapOfOneDollar() {
        for (provider in Provider.entries) {
            assertEquals(1_000_000L, Defaults.of(provider).dailyCapMicros)
        }
    }

    @Test
    fun anEmptyStoreReturnsTheDefaults() = runBlocking {
        for (provider in Provider.entries) {
            assertEquals(Defaults.of(provider), store.get(provider))
        }
    }

    @Test
    fun savedSettingsComeBackAndLeaveOtherProvidersAlone() = runBlocking {
        val edited = ProviderSettings("some-other-model", Pricing(1_500_000, 7_250_000), 250_000)

        store.set(Provider.CHATGPT, edited)

        assertEquals(edited, store.get(Provider.CHATGPT))
        assertEquals(Defaults.of(Provider.CLAUDE), store.get(Provider.CLAUDE))
        assertEquals(Defaults.of(Provider.DEEPSEEK), store.get(Provider.DEEPSEEK))
        assertEquals(edited, store.all.first()[Provider.CHATGPT])
    }

    @Test
    fun savedSettingsSurviveReopeningTheStore() = runBlocking {
        val edited = Defaults.of(Provider.DEEPSEEK).copy(dailyCapMicros = 0)

        store.set(Provider.DEEPSEEK, edited)

        assertEquals(edited, SettingsStore(storage.dataStore).get(Provider.DEEPSEEK))
    }

    @Test
    fun theModelIdIsTrimmed() = runBlocking {
        store.set(Provider.CLAUDE, Defaults.of(Provider.CLAUDE).copy(modelId = "  my-model \n"))

        assertEquals("my-model", store.get(Provider.CLAUDE).modelId)
    }

    @Test
    fun invalidSettingsCannotBeBuilt() {
        val pricing = Pricing(1, 1)

        assertThrows(IllegalArgumentException::class.java) { ProviderSettings(" ", pricing, 1) }
        assertThrows(IllegalArgumentException::class.java) { ProviderSettings("m", pricing, -1) }
    }
}
