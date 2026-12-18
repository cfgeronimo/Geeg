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
    /** A call was asked for and is getting ready (the voice and the hearing load); not listening yet. */
    val starting: Boolean = false,
    val call: CallState = CallState(),
    val problem: String? = null,
    /** Kokoro's files are on the phone, so the voice switch is shown. */
    val kokoroAvailable: Boolean = false,
    /** cfg picked Kokoro; Piper otherwise. Applies from the next call. */
    val kokoro: Boolean = false,
    /** cfg picked speech-android's hearing (Parakeet-EOU + Smart Turn); Geeg's own otherwise. */
    val soniqo: Boolean = false,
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
    private var session: CallSession? = null
    private var testRecorder: CallTestRecorder? = null

    /** Pause: Geeg stops talking and stops listening until [resume]. */
    fun pause() { session?.pause() }

    fun resume() { session?.resume() }

    /** Try again: asks the last thing cfg said once more, after a turn failed. */
    fun retry() { session?.retry() }

    /**
     * Says [spoken] in the running call when Geeg is free, and keeps [kept] as the line (the
     * conductor's news that a laptop job came back). False when no call is running.
     */
    fun announce(spoken: String, kept: String = spoken): Boolean {
        val running = session ?: return false
        running.announce(spoken, kept)
        return true
    }
    private val audio = context.getSystemService(AudioManager::class.java)
    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    init {
        _state.value = idle()
    }

    private fun idle() = CallUiState(
        kokoroAvailable = container.callModels.hasKokoro,
        kokoro = prefs.getBoolean(KEY_KOKORO, false),
        soniqo = prefs.getBoolean(KEY_SONIQO, false),
    )

    private fun update(change: CallUiState.() -> CallUiState) {
        _state.value = _state.value.change()
    }

    /** Piper (fast) or Kokoro (nicer, slower); used from the next call. */
    fun useKokoro(on: Boolean) {
        prefs.edit().putBoolean(KEY_KOKORO, on).apply()
        update { copy(kokoro = on) }
    }

    /** Geeg's own hearing or speech-android's; used from the next call. */
    fun useSoniqo(on: Boolean) {
        prefs.edit().putBoolean(KEY_SONIQO, on).apply()
        update { copy(soniqo = on) }
    }

    /** Call only after RECORD_AUDIO is granted. */
    fun start() {
        if (job != null) return
        container.callModels.missing()?.let { problem ->
            update { copy(problem = "$problem Copy them to ${container.callModels.root.path}.") }
            return
        }
        update { copy(starting = true, problem = null) }
        container.callBegins()
        job = viewModelScope.launch {
            try {
                val models = container.callModels
                // The model loads and reads the call prompt while the voice starts and cfg talks.
                launch(Dispatchers.Default) { container.callBrain.warmUp() }
                val voice = withContext(Dispatchers.Default) { SherpaMouth(models, _state.value.kokoro) }
                mouth = voice
                app.geeg.wakeword.WakeWord.callActive.value = true
                audio?.mode = AudioManager.MODE_IN_COMMUNICATION
                audio?.isSpeakerphoneOn = true
                CallLog.info("call started: hearing ${models.hearing}")
                // Test-only: recorded questions instead of the microphone, when the laptop left a run
                // for this call (see CallTest). Null in normal use.
                val test = CallTest.take(context.filesDir)
                var sessionRef: CallSession? = null
                val recorder = test?.let { CallTestRecorder(it) }
                testRecorder = recorder
                val testMic = test?.let { run ->
                    CallLog.info("call test: batch ${run.batch}, ${run.cases.size} recorded questions instead of the microphone")
                    QueueMic(
                        cases = run.cases,
                        idle = { sessionRef?.state?.value?.let { it.phase == CallPhase.LISTENING && !it.paused } ?: false },
                        onClipEnd = { case -> recorder?.clipEnded(case, sessionRef?.state?.value?.lines?.size ?: 0) },
                        onDone = { recorder?.close(); viewModelScope.launch { end() } },
                        // speech-android waits up to 1.5 s of silence before it calls a sentence finished, so the
                        // call still looks idle that long after a question; the next one must not start in that gap
                        // (N30, Dec 18: question 2 was fed while question 1 was still being answered).
                        settleMillis = if (_state.value.soniqo) 4_000 else 1_500,
                    )
                }
                val ears = if (testMic != null) {
                    if (_state.value.soniqo) SoniqoEars(context) { testMic } else SegmentEars(models) { testMic }
                } else if (_state.value.soniqo) {
                    SoniqoEars(context)
                } else if (models.hearing == CallModels.Hearing.STREAMING_ZIPFORMER) {
                    SherpaEars(models)
                } else {
                    SegmentEars(models)
                }
                val session = CallSession(
                    ears = ears,
                    mouth = voice,
                    brain = container.callBrain,
                    commands = container.commandRunner,
                    scope = this,
                    seed = container.conversation.current.value.map { it.message },
                    onRemember = { container.conversation.add(it, app.geeg.conversation.Channel.CALL) },
                    greeting = GREETINGS.random(),
                    fillerAfterMillis = FILLER_AFTER_MILLIS,
                    onHangUp = { end() },
                )
                this@CallViewModel.session = session
                sessionRef = session
                container.callAnnouncer = ::announce
                if (recorder != null) launch { session.state.collect { recorder.onState(it) } }
                CallService.start(context)
                update { copy(active = true, starting = false, problem = null) }
                launch { session.state.collectLatest { call -> update { copy(active = true, call = call) } } }
                session.start().join()
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                CallLog.problem("call failed", e)
                update { copy(active = false, starting = false, problem = "The call could not start: ${e.message}") }
            } finally {
                container.callAnnouncer = null
                session = null
                testRecorder?.close()
                testRecorder = null
                endAudio()
            }
        }
    }

    fun end() {
        job?.cancel()
        job = null
        _state.value = idle()
    }

    private fun endAudio() {
        app.geeg.wakeword.WakeWord.callActive.value = false
        CallService.stop(context)
        mouth?.release()
        mouth = null
        audio?.isSpeakerphoneOn = false
        audio?.mode = AudioManager.MODE_NORMAL
    }

    override fun onCleared() {
        end()
    }

    companion object {
        private const val PREFS = "geeg_call"
        private const val KEY_KOKORO = "kokoro_voice"
        private const val KEY_SONIQO = "soniqo_hearing"
        private const val FILLER_AFTER_MILLIS = 1_300L
        private val GREETINGS = listOf("Hey los.", "Hey, what's up?", "Hey boss, I'm here.", "Yo, what's going on?")

        fun factory(context: Context, container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer { CallViewModel(context.applicationContext, container) }
        }
    }
}
