package app.geeg.call

import app.geeg.commands.CommandParser
import app.geeg.commands.CommandRunner
import app.geeg.local.LocalText
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.CancellationException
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

    /** Gets ready to answer (loads the model, reads the call prompt) while cfg starts talking. */
    suspend fun warmUp() = Unit
}

enum class CallPhase { LISTENING, THINKING, SPEAKING }

data class CallState(
    val phase: CallPhase = CallPhase.LISTENING,
    val heard: String = "",
    val said: String = "",
    /** This call's finished turns, oldest first, for the live transcript. */
    val lines: List<ChatMessage> = emptyList(),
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
    /** Earlier lines of the shared conversation, so the call carries on from the chat. */
    seed: List<ChatMessage> = emptyList(),
    /** Called with each line the call adds, to keep the shared history. */
    private val onRemember: (ChatMessage) -> Unit = {},
    /** Said as soon as the call opens, like picking up the phone. Null for none. */
    private val greeting: String? = null,
    /** If no words are ready by then, Geeg says a short filler so the line never goes dead. 0 = off. */
    private val fillerAfterMillis: Long = 0,
    /** Called after cfg says goodbye and Geeg answers it. */
    private val onHangUp: () -> Unit = {},
) {
    private val _state = MutableStateFlow(CallState())
    val state: StateFlow<CallState> = _state.asStateFlow()

    private val _history = seed.takeLast(MAX_TURNS).toMutableList()
    val history: List<ChatMessage> get() = synchronized(_history) { _history.toList() }

    private var turn: Job? = null

    fun start(): Job = scope.launch {
        greeting?.let { hello ->
            synchronized(answer) { answer.setLength(0); answer.append(hello) }
            _state.update { it.copy(phase = CallPhase.SPEAKING, heard = "", said = hello) }
            turn = launch {
                mouth.say(hello)
                // The greeting stays on screen as the first line of the transcript (not in the model's history).
                _state.update {
                    it.copy(
                        phase = CallPhase.LISTENING,
                        said = hello,
                        lines = (it.lines + ChatMessage(ChatMessage.Role.ASSISTANT, hello)).takeLast(MAX_LINES),
                    )
                }
            }
        }
        ears.hear().collect(::onHeard)
    }

    /** Everything Geeg has written for the current turn, to tell its own echo from cfg's words. */
    private val answer = StringBuilder()

    private fun onHeard(heard: Heard) {
        val busy = _state.value.phase != CallPhase.LISTENING
        when (heard) {
            // Voice activity alone never interrupts: a cough, the TV or Geeg's own echo would cut
            // every answer off. Only recognised words that are not Geeg's own do.
            Heard.SpeechStarted -> Unit
            is Heard.Partial -> if (!busy) {
                _state.update { it.copy(heard = heard.text) }
            } else if (isCfgTalking(heard.text, minWords = 2)) {
                bargeIn()
                _state.update { it.copy(heard = heard.text) }
            }
            is Heard.Final -> if (heard.text.isNotBlank()) {
                if (busy) {
                    if (!isCfgTalking(heard.text, minWords = 1)) return
                    bargeIn()
                }
                startTurn(heard.text.trim())
            }
        }
    }

    /**
     * True when [text] has at least [minWords] words and is not mostly words Geeg itself is saying
     * (the echo canceller on the speaker is good, not perfect).
     */
    private fun isCfgTalking(text: String, minWords: Int): Boolean {
        val words = CallWords.of(text)
        if (words.size < minWords) return false
        if (_state.value.phase != CallPhase.SPEAKING) return true
        val own = CallWords.of(synchronized(answer) { answer.toString() }).toSet()
        val echoed = words.count { it in own }
        return echoed * 10 < words.size * 6
    }

    private fun bargeIn() {
        turn?.cancel()
        turn = null
        mouth.stop()
        _state.update { it.copy(phase = CallPhase.LISTENING) }
    }

    private fun startTurn(text: String) {
        if (GOODBYE.matches(text.trim().lowercase())) {
            remember(ChatMessage(ChatMessage.Role.USER, text))
            _state.update { it.copy(phase = CallPhase.SPEAKING, heard = text, said = BYE) }
            turn = scope.launch {
                runCatching { mouth.say(BYE) }
                remember(ChatMessage(ChatMessage.Role.ASSISTANT, BYE))
                onHangUp()
            }
            return
        }
        remember(ChatMessage(ChatMessage.Role.USER, text))
        synchronized(answer) { answer.setLength(0) }
        _state.update { it.copy(phase = CallPhase.THINKING, heard = text, said = "") }
        val pieces = Channel<String>(Channel.UNLIMITED)
        val spoken = StringBuilder()
        turn = scope.launch {
            val speaker = launch {
                for (piece in pieces) {
                    _state.update { it.copy(phase = CallPhase.SPEAKING) }
                    if (piece.startsWith(FILLER_MARK)) {
                        mouth.say(piece.removePrefix(FILLER_MARK))
                        continue
                    }
                    mouth.say(piece)
                    synchronized(spoken) { spoken.append(piece).append(' ') }
                    _state.update { it.copy(said = synchronized(spoken) { spoken.toString().trim() }) }
                }
            }
            val filler = if (fillerAfterMillis > 0) launch {
                kotlinx.coroutines.delay(fillerAfterMillis)
                val words = FILLERS[(fillerCount++) % FILLERS.size]
                synchronized(answer) { answer.append(' ').append(words) } // so its echo never counts as cfg
                pieces.trySend(FILLER_MARK + words)
            } else null
            fun send(piece: String) {
                filler?.cancel()
                pieces.trySend(piece)
            }
            try {
                val chunker = SentenceChunker(firstMinWords = 4)
                val head = StringBuilder()
                var isCommand: Boolean? = null
                val full = brain.reply(history) { piece ->
                    synchronized(answer) { answer.append(piece) }
                    when (isCommand) {
                        // Hold the first characters back until it is clear whether this is a CMD line.
                        null -> {
                            head.append(piece)
                            val start = head.trimStart(' ', '\n', '`', '*')
                            if (start.length >= 3) {
                                isCommand = start.startsWith("CMD")
                                if (isCommand == false) chunker.add(head.toString()).forEach { send(it) }
                            }
                        }
                        false -> chunker.add(piece).forEach { send(it) }
                        true -> Unit
                    }
                }
                val command = CommandParser.parse(LocalText.clean(full))
                if (command != null) {
                    send(commands.run(command).message)
                } else {
                    if (isCommand == null) chunker.add(head.toString()).forEach { send(it) }
                    chunker.finish()?.let { send(it) }
                }
                filler?.cancel()
                pieces.close()
                speaker.join()
                _state.update { it.copy(phase = CallPhase.LISTENING) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // A failing model or voice must not end the call silently: say so and keep listening.
                CallLog.problem("turn failed", e)
                speaker.cancel()
                runCatching { mouth.say("Sorry, something went wrong on my side.") }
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
        runCatching { onRemember(message) }
        _state.update { it.copy(lines = (it.lines + message).takeLast(MAX_LINES)) }
        synchronized(_history) {
            _history += message
            while (_history.size > MAX_TURNS) _history.removeAt(0)
        }
    }

    private var fillerCount = 0

    private companion object {
        const val MAX_TURNS = 20
        const val MAX_LINES = 60
        const val FILLER_MARK = "\u0000"
        const val BYE = "Okay, talk soon."
        val FILLERS = listOf("Mm, one sec.", "Let me think.", "Okay, hang on.", "Hmm, good question.")
        val GOODBYE = Regex(
            "^(?:ok(?:ay)?,? )?(?:bye|bye bye|goodbye|good bye|hang up|end (?:the )?call|talk (?:to you )?later|" +
                "see you(?: later)?|see ya|that'?s all(?: for now)?|i'?m done)(?:,? geeg)?[.!]*$",
        )
    }
}
