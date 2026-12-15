package app.geeg.call

import app.geeg.commands.CommandParser
import app.geeg.commands.CommandRunner
import app.geeg.local.LocalText
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** What the microphone side reports. */
sealed interface Heard {
    /** cfg started talking (voice activity), possibly over Geeg. */
    data object SpeechStarted : Heard

    /** The words so far, while cfg is still talking. */
    data class Partial(val text: String) : Heard

    /** cfg finished a turn. */
    data class Final(val text: String) : Heard
}

/** Listens for the whole call. */
fun interface Ears {
    fun hear(): Flow<Heard>
}

/** Speaks. [say] returns when the words have been played; [stop] cuts it off at once. */
interface Mouth {
    suspend fun say(text: String)

    fun stop()
}

/** Answers a turn, giving the text to [onText] while it is written. Returns the whole answer. */
fun interface CallBrain {
    suspend fun reply(history: List<ChatMessage>, onText: (String) -> Unit): String
}

enum class CallPhase { LISTENING, THINKING, SPEAKING }

data class CallState(
    val phase: CallPhase = CallPhase.LISTENING,
    val heard: String = "",
    val said: String = "",
)

/**
 * One voice call: hear a turn, answer it while the answer is still being written, sentence by
 * sentence, and stop at once when cfg starts talking over Geeg (barge-in).
 */
class CallSession(
    private val ears: Ears,
    private val mouth: Mouth,
    private val brain: CallBrain,
    private val commands: CommandRunner,
    private val scope: CoroutineScope,
) {
    private val _state = MutableStateFlow(CallState())
    val state: StateFlow<CallState> = _state.asStateFlow()

    private val _history = mutableListOf<ChatMessage>()
    val history: List<ChatMessage> get() = synchronized(_history) { _history.toList() }

    private var turn: Job? = null

    fun start(): Job = scope.launch { ears.hear().collect(::onHeard) }

    private fun onHeard(heard: Heard) {
        when (heard) {
            Heard.SpeechStarted -> if (_state.value.phase != CallPhase.LISTENING) bargeIn()
            is Heard.Partial -> _state.update { it.copy(heard = heard.text) }
            is Heard.Final -> if (heard.text.isNotBlank()) {
                if (_state.value.phase != CallPhase.LISTENING) bargeIn()
                startTurn(heard.text.trim())
            }
        }
    }

    private fun bargeIn() {
        turn?.cancel()
        turn = null
        mouth.stop()
        _state.update { it.copy(phase = CallPhase.LISTENING) }
    }

    private fun startTurn(text: String) {
        remember(ChatMessage(ChatMessage.Role.USER, text))
        _state.value = CallState(CallPhase.THINKING, heard = text)
        val pieces = Channel<String>(Channel.UNLIMITED)
        val spoken = StringBuilder()
        turn = scope.launch {
            val speaker = launch {
                for (piece in pieces) {
                    _state.update { it.copy(phase = CallPhase.SPEAKING) }
                    mouth.say(piece)
                    synchronized(spoken) { spoken.append(piece).append(' ') }
                    _state.update { it.copy(said = synchronized(spoken) { spoken.toString().trim() }) }
                }
            }
            try {
                val chunker = SentenceChunker()
                val head = StringBuilder()
                var isCommand: Boolean? = null
                val full = brain.reply(history) { piece ->
                    when (isCommand) {
                        // Hold the first characters back until it is clear whether this is a CMD line.
                        null -> {
                            head.append(piece)
                            val start = head.trimStart(' ', '\n', '`', '*')
                            if (start.length >= 3) {
                                isCommand = start.startsWith("CMD")
                                if (isCommand == false) chunker.add(head.toString()).forEach { pieces.trySend(it) }
                            }
                        }
                        false -> chunker.add(piece).forEach { pieces.trySend(it) }
                        true -> Unit
                    }
                }
                val command = CommandParser.parse(LocalText.clean(full))
                if (command != null) {
                    pieces.trySend(commands.run(command).message)
                } else {
                    if (isCommand == null) chunker.add(head.toString()).forEach { pieces.trySend(it) }
                    chunker.finish()?.let { pieces.trySend(it) }
                }
                pieces.close()
                speaker.join()
                _state.update { it.copy(phase = CallPhase.LISTENING) }
            } finally {
                pieces.close()
                // Only what was actually spoken counts as Geeg's turn, also after a barge-in.
                val said = synchronized(spoken) { spoken.toString().trim() }
                if (said.isNotEmpty()) remember(ChatMessage(ChatMessage.Role.ASSISTANT, said))
            }
        }
    }

    private fun remember(message: ChatMessage) {
        synchronized(_history) {
            _history += message
            while (_history.size > MAX_TURNS) _history.removeAt(0)
        }
    }

    private companion object {
        const val MAX_TURNS = 20
    }
}
