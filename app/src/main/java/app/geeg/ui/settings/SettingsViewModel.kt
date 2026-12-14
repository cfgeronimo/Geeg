package app.geeg.ui.settings

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.geeg.AppContainer
import app.geeg.keys.ApiKey
import app.geeg.keys.ApiKeyStore
import app.geeg.providers.Provider
import app.geeg.settings.SettingsStore
import app.geeg.spend.SpendStore
import java.security.GeneralSecurityException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Keys, models, prices, caps and today's spend for the Settings screen. A typed key only passes
 * through [saveKey] on its way to the encrypted store; it is never kept in the state.
 */
class SettingsViewModel(
    private val keys: ApiKeyStore,
    private val settings: SettingsStore,
    private val spend: SpendStore,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) : ViewModel() {

    private val _state = MutableStateFlow(SettingsUiState())
    val state: StateFlow<SettingsUiState> = _state.asStateFlow()

    init {
        viewModelScope.launch {
            val saved = withContext(io) { Provider.entries.associateWith(keys::has) }
            changeAll { it.copy(keyStatus = statusOf(saved.getValue(it.provider))) }
        }
        viewModelScope.launch {
            settings.all.collect { all ->
                changeAll { card ->
                    val now = all.getValue(card.provider)
                    // Text the owner is still editing stays; an untouched form follows the store.
                    val form = if (card.hasUnsavedChanges) card.form else ProviderForm.of(now)
                    card.copy(saved = now, form = form)
                }
            }
        }
        viewModelScope.launch {
            spend.today.collect { today ->
                changeAll { it.copy(spentTodayMicros = today.getValue(it.provider)) }
            }
        }
    }

    /** Encrypts and stores a new key. Spaces and line breaks around a pasted key are dropped. */
    fun saveKey(provider: Provider, typed: String) {
        val value = typed.trim()
        if (value.isEmpty()) return
        viewModelScope.launch {
            val stored = try {
                withContext(io) { keys.set(provider, ApiKey(value)) }
                true
            } catch (e: GeneralSecurityException) {
                false
            }
            change(provider) {
                it.copy(keyStatus = if (stored) KeyStatus.SAVED else it.keyStatus, keySaveFailed = !stored)
            }
        }
    }

    fun removeKey(provider: Provider) {
        viewModelScope.launch {
            withContext(io) { keys.clear(provider) }
            change(provider) { it.copy(keyStatus = KeyStatus.NONE, keySaveFailed = false) }
        }
    }

    fun edit(provider: Provider, field: Field, text: String) {
        change(provider) { it.copy(form = it.form.with(field, text), invalid = it.invalid - field) }
    }

    /** Saves the model id, prices and daily cap, or marks the fields that cannot be saved. */
    fun saveSettings(provider: Provider) {
        val form = _state.value.cards.first { it.provider == provider }.form
        val valid = form.toSettings()
        if (valid == null) {
            change(provider) { it.copy(invalid = form.invalidFields()) }
            return
        }
        change(provider) { it.copy(form = ProviderForm.of(valid), invalid = emptySet()) }
        viewModelScope.launch { settings.set(provider, valid) }
    }

    fun resetToday(provider: Provider) {
        viewModelScope.launch { spend.resetToday(provider) }
    }

    private fun statusOf(hasKey: Boolean) = if (hasKey) KeyStatus.SAVED else KeyStatus.NONE

    private fun change(provider: Provider, transform: (ProviderCard) -> ProviderCard) {
        changeAll { if (it.provider == provider) transform(it) else it }
    }

    private fun changeAll(transform: (ProviderCard) -> ProviderCard) {
        _state.update { it.copy(cards = it.cards.map(transform)) }
    }

    companion object {
        fun factory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer {
                SettingsViewModel(container.apiKeyStore, container.settingsStore, container.spendStore)
            }
        }
    }
}
