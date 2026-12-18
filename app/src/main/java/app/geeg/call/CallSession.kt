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

    /**
     * Reads the call so far ([history]) while nobody is talking, so the next answer starts sooner.
     * It is stopped (cancelled) when cfg talks again. Does nothing unless a brain can do that.
     */
    suspend fun readAhead(history: List<ChatMessage>) = Unit
}

enum class CallPhase { LISTENING, THINKING, SPEAKING }

data class CallState(
    val phase: CallPhase = CallPhase.LISTENING,
    val heard: String = "",
    val said: String = "",
    /** This call's finished turns, oldest first, for the live transcript. */
    val lines: List<ChatMessage> = emptyList(),
    /** What Geeg is doing while it thinks ("Checking the weather"); empty when nothing was reported. */
    val step: String = "",
    /** cfg paused the call: Geeg neither listens nor speaks until Resume. */
    val paused: Boolean = false,
    /** The last turn failed; Try again asks the same thing once more. */
    val canRetry: Boolean = false,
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
    private val now: () -> Long = System::currentTimeMillis,
) {
    private val _state = MutableStateFlow(CallState())
    val state: StateFlow<CallState> = _state.asStateFlow()

    private val _history = seed.takeLast(MAX_TURNS).toMutableList()
    val history: List<ChatMessage> get() = synchronized(_history) { _history.toList() }

    private var turn: Job? = null

    /** The brain reading the call so far while nobody talks (see [readAhead]). */
    @Volatile private var ahead: Job? = null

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
            }.also { hi -> hi.invokeOnCompletion { cause -> if (cause == null) free() } }
        }
        try {
            ears.hear().collect(::onHeard)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            // The microphone could not be opened (busy, or the permission was taken away): say so
            // instead of sitting on a silent call.
            CallLog.problem("microphone did not start", e)
            turn?.join()
            _state.update { it.copy(phase = CallPhase.SPEAKING, heard = "", said = MIC_PROBLEM) }
            mouth.say(MIC_PROBLEM)
            _state.update { it.copy(phase = CallPhase.LISTENING) }
        }
    }

    /** Everything Geeg has written for the current turn, to tell its own echo from cfg's words. */
    private val answer = StringBuilder()

    /** Pause: stop talking at once and ignore the microphone until [resume]. */
    fun pause() {
        if (_state.value.paused) return
        bargeIn()
        persistPendingUser()
        _state.update { it.copy(paused = true, heard = "", step = "") }
    }

    fun resume() {
        _state.update { it.copy(paused = false, phase = CallPhase.LISTENING) }
        sayNews()
    }

    /** News waiting to be said (see [announce]), oldest first: what is spoken, and what is kept as the line. */
    private val news = ArrayDeque<Pair<String, String>>()

    /**
     * Something cfg did not just ask for but should hear (a laptop job came back). It is said when
     * Geeg is free: not over cfg, not over its own answer, not while paused. It becomes a line of
     * the call like any other, so Geeg knows what cfg heard; talking over it stops it like any answer.
     * [kept] is the line as it is remembered, when that differs from the spoken words (a link to the result).
     */
    fun announce(text: String, kept: String = text) {
        val line = text.trim()
        if (line.isEmpty()) return
        synchronized(news) { news.addLast(line to kept.trim().ifEmpty { line }) }
        sayNews()
    }

    private fun sayNews() {
        val s = _state.value
        if (s.paused || s.phase != CallPhase.LISTENING || turn?.isActive == true) return
        val (line, kept) = synchronized(news) { news.removeFirstOrNull() } ?: return
        ahead?.cancel()
        // In the history before it is spoken: if cfg talks over it, his line still comes after it.
        remember(ChatMessage(ChatMessage.Role.ASSISTANT, kept))
        synchronized(answer) { answer.setLength(0); answer.append(line) } // so its echo never counts as cfg
        // Words over the news start cfg's own turn; they are never joined to an older sentence.
        turnSpoke = true
        _state.update { it.copy(phase = CallPhase.SPEAKING, heard = "", said = line, step = "") }
        turn = scope.launch {
            mouth.say(line)
            _state.update { it.copy(phase = CallPhase.LISTENING) }
        }.also { said -> said.invokeOnCompletion { cause -> if (cause == null) free() } }
    }

    /** Geeg finished talking: news that waited is said; with none, the brain reads ahead. */
    private fun free() {
        sayNews()
        readAhead()
    }

    /**
     * While nobody talks the brain may read the call so far, so its next answer starts sooner
     * (N30, Dec 18: 3 to 5 s of reading the last exchange before each answer). Stopped as soon as
     * cfg talks, Geeg has news to say, or the call is paused.
     */
    private fun readAhead() {
        val s = _state.value
        if (s.paused || s.phase != CallPhase.LISTENING || turn?.isActive == true) return
        ahead?.cancel()
        ahead = scope.launch {
            try {
                brain.readAhead(history)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // Only a head start is lost; the next turn reads what it needs itself.
                CallLog.problem("reading ahead failed", e)
            }
        }
    }

    /** Asks the last thing cfg said again, after a turn failed. */
    fun retry() {
        if (_state.value.paused || _state.value.phase != CallPhase.LISTENING) return
        val last = synchronized(_history) { _history.lastOrNull() }?.takeIf { it.role == ChatMessage.Role.USER } ?: return
        startTurn(last.text, alreadyRemembered = true)
    }

    /** When the current turn started, and whether anything of its answer has been spoken yet. */
    private var turnStartedAt = 0L
    @Volatile private var turnSpoke = false

    private fun onHeard(heard: Heard) {
        if (_state.value.paused) return
        val busy = _state.value.phase != CallPhase.LISTENING
        // cfg paused mid-sentence and the rest arrived while Geeg was still thinking: one turn, not two.
        if (heard is Heard.Final && heard.text.isNotBlank() && busy && !turnSpoke &&
            now() - turnStartedAt < MERGE_MILLIS
        ) {
            val earlier = synchronized(_history) { _history.lastOrNull() }?.takeIf { it.role == ChatMessage.Role.USER }
            if (earlier != null) {
                bargeIn()
                val joined = earlier.text.trimEnd('.', ' ') + " " + heard.text.trim()
                replaceLastUser(joined)
                startTurn(joined, alreadyRemembered = true)
                return
            }
        }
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
        ahead?.cancel()
        turn?.cancel()
        turn = null
        mouth.stop()
        _state.update { it.copy(phase = CallPhase.LISTENING) }
    }

    private fun startTurn(text: String, alreadyRemembered: Boolean = false) {
        ahead?.cancel()
        if (!alreadyRemembered && GOODBYE.matches(text.trim().lowercase())) {
            remember(ChatMessage(ChatMessage.Role.USER, text))
            _state.update { it.copy(phase = CallPhase.SPEAKING, heard = text, said = BYE) }
            turn = scope.launch {
                runCatching { mouth.say(BYE) }
                remember(ChatMessage(ChatMessage.Role.ASSISTANT, BYE))
                onHangUp()
            }
            return
        }
        // The shared history gets cfg's line once Geeg answers it, so a sentence that is joined
        // with its second half (see onHeard) is saved once, whole.
        if (!alreadyRemembered) remember(ChatMessage(ChatMessage.Role.USER, text), persist = false)
        synchronized(answer) { answer.setLength(0) }
        turnStartedAt = now()
        turnSpoke = false
        _state.update { it.copy(phase = CallPhase.THINKING, heard = text, said = "", step = "", canRetry = false) }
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
                    if (!turnSpoke) {
                        turnSpoke = true
                        persistPendingUser()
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
                val progress = app.geeg.providers.Progress { step -> _state.update { it.copy(step = step) } }
                val full = kotlinx.coroutines.withContext(progress) { brain.reply(history) { piece ->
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
                } }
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
                _state.update { it.copy(phase = CallPhase.LISTENING, canRetry = true) }
            } finally {
                pieces.close()
                // A cancelled turn (barge-in, pause, a joined sentence) leaves cfg's line for the next one.
                if (turnSpoke || coroutineContext[Job]?.isCancelled != true) persistPendingUser()
                // Only what was actually spoken counts as Geeg's turn, also after a barge-in.
                val said = synchronized(spoken) { spoken.toString().trim() }
                if (said.isNotEmpty()) remember(ChatMessage(ChatMessage.Role.ASSISTANT, said))
            }
        }.also { answered -> answered.invokeOnCompletion { cause -> if (cause == null) free() } }
    }

    /** cfg's line that is on screen and in the history but not yet in the shared conversation. */
    private var pendingUser: ChatMessage? = null

    private fun remember(message: ChatMessage, persist: Boolean = true) {
        // Anything new means the earlier line is settled.
        persistPendingUser()
        if (persist) runCatching { onRemember(message) } else pendingUser = message
        _state.update { it.copy(lines = (it.lines + message).takeLast(MAX_LINES)) }
        synchronized(_history) {
            _history += message
            while (_history.size > MAX_TURNS) _history.removeAt(0)
        }
    }

    private fun persistPendingUser() {
        val p = synchronized(this) { pendingUser.also { pendingUser = null } } ?: return
        runCatching { onRemember(p) }
    }

    /** cfg's last line becomes [text] (its second half arrived): on screen, in the history and when saved. */
    private fun replaceLastUser(text: String) {
        val joined = ChatMessage(ChatMessage.Role.USER, text)
        synchronized(_history) {
            val i = _history.indexOfLast { it.role == ChatMessage.Role.USER }
            if (i >= 0) _history[i] = joined
        }
        _state.update { s ->
            val i = s.lines.indexOfLast { it.role == ChatMessage.Role.USER }
            s.copy(lines = if (i >= 0) s.lines.toMutableList().also { it[i] = joined } else s.lines)
        }
        synchronized(this) { if (pendingUser != null) pendingUser = joined }
    }

    private var fillerCount = 0

    companion object {
        const val MIC_PROBLEM = "I can't hear you. The microphone didn't start, so end the call and try again in a moment."
        private const val MAX_TURNS = 20
        private const val MAX_LINES = 60

        /** A second half that arrives this soon after the first, before Geeg has said a word, joins it. */
        private const val MERGE_MILLIS = 4_000L
        private const val FILLER_MARK = "\u0000"
        private const val BYE = "Okay, talk soon."
        private val FILLERS = listOf("Mm, one sec.", "Let me think.", "Okay, hang on.", "Hmm, good question.")
        private val GOODBYE = Regex(
            "^(?:ok(?:ay)?,? )?(?:bye|bye bye|goodbye|good bye|hang up|end (?:the )?call|talk (?:to you )?later|" +
                "see you(?: later)?|see ya|that'?s all(?: for now)?|i'?m done)(?:,? geeg)?[.!]*$",
        )
    }
}
