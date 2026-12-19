package app.geeg.ui.dot

import android.content.Context
import android.content.SharedPreferences
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.geeg.AppContainer
import app.geeg.agent.BrainProvider
import app.geeg.conversation.Channel
import app.geeg.conversation.Line
import app.geeg.dot.DotConductor
import app.geeg.dot.DotJob
import app.geeg.dot.DotPrompt
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * The conductor's screen beside the chat and call view models: the laptop's jobs, the buttons on
 * their cards (allow, deny, stop, thumbs), Geegee's colour, and its first hello.
 */
class DotViewModel(
    private val conductor: DotConductor,
    val jobs: StateFlow<List<DotJob>>,
    val lines: StateFlow<List<Line>>,
    /** Adds a line of Geegee's own to the conversation (its hello, its answer to a button). */
    private val say: (String) -> Unit,
    /** True while one of the phone's tools waits for a yes or no. */
    private val toolAsks: () -> Boolean = { false },
    private val prefs: SharedPreferences? = null,
    /** True while a laptop is linked for hand-offs; on its own Geegee says nothing about one. */
    val laptop: () -> Boolean = { false },
    /** The cloud brain's switch, keys and cfg's pick (its pages in the menu); null where there is none. */
    private val brainSetup: app.geeg.agent.BrainSetup? = null,
    /** The brain itself, for a service's test and its list of models. */
    private val cloudBrain: app.geeg.agent.CloudBrain? = null,
) : ViewModel() {

    private val _brain = MutableStateFlow(app.geeg.agent.BrainSetup.State())

    /** The cloud brain's switch, which services have a key, and cfg's pick. The keys themselves are never shown. */
    val brain: StateFlow<app.geeg.agent.BrainSetup.State> = _brain.asStateFlow()

    private val _brainLive = MutableStateFlow(BrainLive())

    /** What each service last did, and the model lists fetched so far. */
    val brainLive: StateFlow<BrainLive> = _brainLive.asStateFlow()

    /** Opening the Brain page also takes in a link the laptop left since the app started. */
    fun loadBrain() = brainChange { if (it.importHomeLink()) cloudBrain?.forget(BrainProvider.PLAN) }
    fun brainOn(on: Boolean) = brainChange { it.setOn(on) }
    fun brainKeyless(on: Boolean) = brainChange { it.setKeyless(on) }
    fun brainSight(sight: app.geeg.agent.ScreenSight) = brainChange { it.setSight(sight) }

    /** A new key starts clean: what the old one was refused for is forgotten, and its models are listed afresh. */
    fun brainKey(provider: BrainProvider, key: String) = brainChange {
        it.saveKey(provider, key)
        cloudBrain?.forget(provider)
        _brainLive.update { live -> live.copy(models = live.models - provider, unlisted = live.unlisted - provider, homeLine = live.homeLine - provider, homeAt = live.homeAt - provider) }
    }

    /** [provider] null = automatic. */
    fun brainPick(provider: BrainProvider?) = brainChange { it.setChoice(provider) }

    /** [id] null = the service's own picks. */
    fun brainModel(provider: BrainProvider, id: String?) = brainChange { it.setModel(provider, id) }

    /** One small live question to [provider]; its answer shows on the service's page. */
    fun brainTest(provider: BrainProvider) {
        val brain = cloudBrain ?: return
        if (provider in _brainLive.value.testing) return
        _brainLive.update { it.copy(testing = it.testing + provider) }
        viewModelScope.launch {
            val health = runCatching { brain.check(provider, brainSetup?.model(provider)) }.getOrNull()
            _brainLive.update { live -> live.copy(testing = live.testing - provider, health = if (health == null) live.health else live.health + (provider to health)) }
            // An answer tells the laptop how much of the plan is used: its line is read again.
            if (provider.home) brainHome(provider)
        }
    }

    /** Asks [provider] which models it has, once. */
    fun brainModels(provider: BrainProvider) {
        val brain = cloudBrain ?: return
        val live = _brainLive.value
        if (provider in live.listing || provider in live.models) return
        _brainLive.update { it.copy(listing = it.listing + provider, unlisted = it.unlisted - provider) }
        viewModelScope.launch {
            val list = runCatching { brain.models(provider) }.getOrNull()
            _brainLive.update {
                it.copy(
                    listing = it.listing - provider,
                    models = if (list == null) it.models else it.models + (provider to list),
                    unlisted = if (list == null) it.unlisted + provider else it.unlisted,
                )
            }
        }
    }

    /** Looks for a service on the laptop and shows what it says about itself. Nothing is asked of Claude. */
    fun brainHome(provider: BrainProvider) {
        val brain = cloudBrain ?: return
        if (!provider.home || provider in _brainLive.value.looking) return
        _brainLive.update { it.copy(looking = it.looking + provider) }
        viewModelScope.launch {
            val status = runCatching { brain.homeStatus(provider) }.getOrNull()
            // The router may have given the laptop another address: the link follows what the laptop says.
            if (status != null) runCatching { brainSetup?.moveHome(provider, status.addresses) }
            val line = status?.line
            val at = runCatching { brainSetup?.homeAddresses(provider) }.getOrNull().orEmpty()
            _brainLive.update {
                it.copy(looking = it.looking - provider, homeLine = it.homeLine + (provider to (line ?: BrainLive.NOT_REACHED)), homeAt = it.homeAt + (provider to at))
            }
        }
    }

    private fun brainChange(change: suspend (app.geeg.agent.BrainSetup) -> Unit) {
        val setup = brainSetup ?: return
        viewModelScope.launch {
            runCatching { change(setup) }
            runCatching { _brain.value = setup.state() }
            cloudBrain?.let { brain ->
                _brainLive.update { live -> live.copy(health = BrainProvider.entries.mapNotNull { p -> brain.health(p)?.let { p to it } }.toMap()) }
            }
        }
    }

    private val _accent = MutableStateFlow(prefs?.getInt(ACCENT, 0) ?: 0)

    /** Which of [DotColors.Accents] Geegee wears. */
    val accent: StateFlow<Int> = _accent.asStateFlow()

    fun pickAccent(index: Int) {
        _accent.value = index
        prefs?.edit()?.putInt(ACCENT, index)?.apply()
    }

    /** Geegee's first line, once, when the app opens on an empty conversation for the first time. */
    fun hello() {
        if (prefs?.getBoolean(HELLO, false) == true) return
        prefs?.edit()?.putBoolean(HELLO, true)?.apply()
        if (lines.value.isEmpty()) say(DotPrompt.hello(runCatching { laptop() }.getOrDefault(false)))
    }

    fun toolWaiting(): Boolean = runCatching { toolAsks() }.getOrDefault(false)

    private var openedOnce = false

    /** True the first time the screen opens after the app starts (for "listen when the app opens"). */
    fun firstOpen(): Boolean = !openedOnce.also { openedOnce = true }

    fun approve(id: String) = act { conductor.approve(id) }
    fun deny(id: String) = act { conductor.deny(id) }
    fun cancel(id: String) = act { conductor.cancel(id) }
    fun rate(id: String, good: Boolean) = act { conductor.rate(id, good) }

    /** cfg opened the result of [id]: it counts as heard. */
    fun opened(id: String) = conductor.told(id)

    /** A button's answer goes into the thread as Geegee's own line, like a spoken one would. */
    private fun act(what: suspend () -> String) {
        viewModelScope.launch { runCatching { what() }.getOrNull()?.takeIf { it.isNotBlank() }?.let(say) }
    }

    companion object {
        private const val ACCENT = "accent"
        private const val HELLO = "hello"

        fun factory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer {
                DotViewModel(
                    conductor = container.conductor,
                    jobs = container.dotJobs.jobs,
                    lines = container.conversation.current,
                    say = { text -> container.conversation.add(ChatMessage(ChatMessage.Role.ASSISTANT, text), Channel.TASK) },
                    toolAsks = { container.phoneTools.runner.waitingForYes },
                    prefs = container.appContext.getSharedPreferences("geegee_dot", Context.MODE_PRIVATE),
                    laptop = { container.laptopLinked },
                    brainSetup = container.brainSetup,
                    cloudBrain = container.cloudBrain,
                )
            }
        }
    }
}
