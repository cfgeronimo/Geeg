package app.geeg.ui.dot

import android.content.Context
import android.content.SharedPreferences
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.geeg.AppContainer
import app.geeg.conversation.Channel
import app.geeg.conversation.Line
import app.geeg.dot.DotConductor
import app.geeg.dot.DotJob
import app.geeg.dot.DotPrompt
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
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
    /** The free brain's switch and keys (its page in the menu); null where there is none. */
    private val brainSetup: app.geeg.agent.BrainSetup? = null,
) : ViewModel() {

    private val _brain = MutableStateFlow(app.geeg.agent.BrainSetup.State())

    /** The free brain's switch, and which services have a key. The keys themselves are never shown. */
    val brain: StateFlow<app.geeg.agent.BrainSetup.State> = _brain.asStateFlow()

    fun loadBrain() = brainChange { }
    fun brainOn(on: Boolean) = brainChange { it.setOn(on) }
    fun brainKeyless(on: Boolean) = brainChange { it.setKeyless(on) }
    fun brainSight(sight: app.geeg.agent.ScreenSight) = brainChange { it.setSight(sight) }
    fun brainKey(provider: app.geeg.agent.FreeProvider, key: String) = brainChange { it.saveKey(provider, key) }

    private fun brainChange(change: suspend (app.geeg.agent.BrainSetup) -> Unit) {
        val setup = brainSetup ?: return
        viewModelScope.launch {
            runCatching { change(setup) }
            runCatching { _brain.value = setup.state() }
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
                )
            }
        }
    }
}
