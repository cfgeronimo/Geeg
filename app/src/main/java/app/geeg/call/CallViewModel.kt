package app.geeg.call

import android.content.Context
import android.media.AudioManager
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.geeg.AppContainer
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** What the call screen shows. [problem] is set when a call cannot start. */
data class CallUiState(
    val active: Boolean = false,
    val call: CallState = CallState(),
    val problem: String? = null,
)

/** Starts and ends a live voice call. The call ends when the screen is left. */
class CallViewModel(
    private val context: Context,
    private val container: AppContainer,
) : ViewModel() {
    private val _state = MutableStateFlow(CallUiState())
    val state: StateFlow<CallUiState> = _state.asStateFlow()

    private var job: Job? = null
    private var mouth: SherpaMouth? = null
    private val audio = context.getSystemService(AudioManager::class.java)

    /** Call only after RECORD_AUDIO is granted. */
    fun start() {
        if (job != null) return
        container.callModels.missing()?.let { problem ->
            _state.value = CallUiState(problem = "$problem Copy them to ${container.callModels.root.path}.")
            return
        }
        job = viewModelScope.launch {
            try {
                val voice = withContext(Dispatchers.Default) { SherpaMouth(container.callModels) }
                mouth = voice
                audio?.mode = AudioManager.MODE_IN_COMMUNICATION
                audio?.isSpeakerphoneOn = true
                val session = CallSession(
                    ears = SherpaEars(container.callModels),
                    mouth = voice,
                    brain = container.callBrain,
                    commands = container.commandRunner,
                    scope = this,
                )
                _state.value = CallUiState(active = true)
                launch { session.state.collectLatest { call -> _state.value = CallUiState(active = true, call = call) } }
                session.start().join()
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.value = CallUiState(problem = "The call could not start: ${e.message}")
            } finally {
                endAudio()
            }
        }
    }

    fun end() {
        job?.cancel()
        job = null
        _state.value = CallUiState()
    }

    private fun endAudio() {
        mouth?.release()
        mouth = null
        audio?.isSpeakerphoneOn = false
        audio?.mode = AudioManager.MODE_NORMAL
    }

    override fun onCleared() {
        end()
    }

    companion object {
        fun factory(context: Context, container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer { CallViewModel(context.applicationContext, container) }
        }
    }
}
