package app.geeg.ui.settings

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.geeg.AppContainer
import app.geeg.RootGrants
import app.geeg.assist.AssistSettingsStore
import app.geeg.keys.ApiKey
import app.geeg.keys.ApiKeyStore
import app.geeg.local.PhoneModel
import app.geeg.local.PhoneModelFiles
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
    private val phoneModels: PhoneModelFiles = PhoneModelFiles.None,
    private val assist: AssistSettingsStore? = null,
    /** Runs after the "Phone tools" switch is saved; the app passes root grants (decision D1). */
    private val onPhoneToolsChanged: (Boolean) -> Unit = {},
    private val laptopLinks: app.geeg.laptop.LaptopLinkStore? = null,
    private val laptopState: kotlinx.coroutines.flow.Flow<app.geeg.laptop.LinkState>? = null,
) : ViewModel() {

    private val _state = MutableStateFlow(SettingsUiState())
    val state: StateFlow<SettingsUiState> = _state.asStateFlow()

    init {
        viewModelScope.launch {
            val saved = withContext(io) { Provider.entries.associateWith(keys::has) }
            changeAll { it.copy(keyStatus = statusOf(saved.getValue(it.provider))) }
        }
        viewModelScope.launch {
            val present = withContext(io) { PhoneModel.entries.filter { phoneModels.fileFor(it) != null }.toSet() }
            _state.update { it.copy(phone = it.phone.copy(present = present, folder = phoneModels.folder)) }
        }
        viewModelScope.launch {
            settings.all.collect { all ->
                val selected = PhoneModel.byId(all.getValue(Provider.ON_PHONE).modelId)
                _state.update { it.copy(phone = it.phone.copy(selected = selected)) }
                changeAll { card ->
                    val now = all.getValue(card.provider)
                    // Text the owner is still editing stays; an untouched form follows the store.
                    val form = if (card.hasUnsavedChanges) card.form else ProviderForm.of(now)
                    card.copy(saved = now, form = form)
                }
            }
        }
        assist?.let { store ->
            viewModelScope.launch {
                store.settings.collect { a -> _state.update { it.copy(phoneTools = a.phoneTools, smartConversation = a.smartConversation, projectsMemory = a.projectsMemory, laptopHandoff = a.laptopHandoff, memorySync = a.memorySync, testAgent = a.testAgent, conductor = a.conductor, listenOnOpen = a.listenOnOpen) } }
            }
        }
        laptopState?.let { flow ->
            viewModelScope.launch { flow.collect { st -> _state.update { it.copy(laptopState = st) } } }
        }
        laptopLinks?.let { links ->
            viewModelScope.launch {
                val url = withContext(io) { links.get()?.url }
                _state.update { it.copy(laptopUrl = url) }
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

    /** Which model file the phone runs. Takes effect on the next message. */
    fun pickPhoneModel(model: PhoneModel) {
        _state.update { it.copy(phone = it.phone.copy(selected = model)) }
        viewModelScope.launch {
            val current = settings.get(Provider.ON_PHONE)
            settings.set(Provider.ON_PHONE, current.copy(modelId = model.id))
        }
    }

    /** Turns the phone tools on or off. */
    fun setPhoneTools(on: Boolean) {
        val store = assist ?: return
        viewModelScope.launch {
            store.set(store.get().copy(phoneTools = on))
            withContext(io) { onPhoneToolsChanged(on) }
        }
    }

    /** Turns Geeg's persona and memory context on or off. */
    fun setSmartConversation(on: Boolean) {
        val store = assist ?: return
        viewModelScope.launch { store.set(store.get().copy(smartConversation = on)) }
    }

    /** Turns project and memory commands on or off. */
    fun setProjectsMemory(on: Boolean) {
        val store = assist ?: return
        viewModelScope.launch { store.set(store.get().copy(projectsMemory = on)) }
    }

    /** Turns Laptop hand-off on or off. */
    fun setLaptopHandoff(on: Boolean) {
        val store = assist ?: return
        viewModelScope.launch { store.set(store.get().copy(laptopHandoff = on)) }
    }

    /** Turns the phone's view of the laptop's testing agent on or off. */
    fun setTestAgent(on: Boolean) {
        val store = assist ?: return
        viewModelScope.launch { store.set(store.get().copy(testAgent = on)) }
    }

    /** Turns the conductor (the thread with Geegee as the home screen) on or off. */
    fun setConductor(on: Boolean) {
        val store = assist ?: return
        viewModelScope.launch { store.set(store.get().copy(conductor = on)) }
    }

    /** With the conductor on: whether a call starts as soon as the app opens. */
    fun setListenOnOpen(on: Boolean) {
        val store = assist ?: return
        viewModelScope.launch { store.set(store.get().copy(listenOnOpen = on)) }
    }

    /** Turns the memory copy on the laptop on or off. */
    fun setMemorySync(on: Boolean) {
        val store = assist ?: return
        viewModelScope.launch { store.set(store.get().copy(memorySync = on)) }
    }

    /** Saves the laptop app's URL and phone token (encrypted). The token is not kept in the state. */
    fun saveLaptopLink(url: String, token: String) {
        val links = laptopLinks ?: return
        viewModelScope.launch {
            val saved = withContext(io) { links.set(url, token) }
            if (saved) _state.update { it.copy(laptopUrl = links.get()?.url) }
        }
    }

    fun unlinkLaptop() {
        val links = laptopLinks ?: return
        viewModelScope.launch {
            withContext(io) { links.clear() }
            _state.update { it.copy(laptopUrl = null) }
        }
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
                SettingsViewModel(
                    keys = container.apiKeyStore,
                    settings = container.settingsStore,
                    spend = container.spendStore,
                    phoneModels = container.phoneModels,
                    assist = container.assistSettings,
                    onPhoneToolsChanged = { on -> RootGrants.apply(container.appContext, on) },
                    laptopLinks = container.laptopLinks,
                    laptopState = container.handoff.state,
                )
            }
        }
    }
}
