package app.geeg.ui.chat

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.geeg.AppContainer
import app.geeg.conversation.Channel
import app.geeg.conversation.ConversationStore
import app.geeg.conversation.Line
import app.geeg.local.LocalText
import app.geeg.providers.AnswerStream
import app.geeg.providers.ChatMessage
import app.geeg.providers.Progress
import app.geeg.providers.Provider
import app.geeg.providers.Steps
import app.geeg.router.RouteResult
import app.geeg.ui.chat.ChatItem.Problem
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** The chat screen's view of the model router. */
fun interface ChatRouter {
    suspend fun send(conversation: List<ChatMessage>, pick: Provider?): RouteResult
}

/**
 * Holds the conversation, in memory only, and runs one call at a time. Leaving the app's task
 * clears the ViewModel, which cancels a running call.
 */
class ChatViewModel(
    private val router: ChatRouter,
    spentTodayMicros: Flow<Long>,
    /** The history shared with the voice call; null keeps the chat in memory only. */
    private val conversation: ConversationStore? = null,
    private val now: () -> Long = System::currentTimeMillis,
) : ViewModel() {

    private val _state = MutableStateFlow(ChatUiState())
    val state: StateFlow<ChatUiState> = _state.asStateFlow()

    private var call: Job? = null
    private var nextId = 0L

    /** Ids of shared-history lines already shown, so call turns are added once. */
    private val shownLines = mutableSetOf<Long>()

    /** False only while the saved history is first loaded into the screen. */
    private var started = false

    init {
        viewModelScope.launch {
            spentTodayMicros.collect { micros -> _state.update { it.copy(spentTodayMicros = micros) } }
        }
        conversation?.let { store ->
            viewModelScope.launch {
                store.current.collect { lines ->
                    val fresh = lines.filter { it.id !in shownLines }
                    if (lines.isEmpty() && shownLines.isNotEmpty()) shownLines.clear()
                    if (fresh.isEmpty()) return@collect
                    shownLines += fresh.map { it.id }
                    if (!started) offerResume(lines)
                    // Lines this screen wrote itself are already on screen; the call's are added here.
                    val fromCall = fresh.filter { it.channel != Channel.CHAT || !started }.map(::itemOfLine)
                    if (fromCall.isNotEmpty()) _state.update { it.copy(items = it.items.withoutProblem() + fromCall) }
                }
            }
        }
        started = true
    }

    /** Sets the model chip. Null is Auto. */
    fun pick(provider: Provider?) {
        _state.update { it.copy(pick = provider) }
    }

    fun send(text: String) {
        val message = text.trim()
        if (message.isEmpty() || _state.value.sending) return
        _state.update { it.copy(items = it.items.withoutProblem() + ChatItem.User(newId(), message), resume = null) }
        remember(ChatMessage(ChatMessage.Role.USER, message))
        ask()
    }

    /** Asks again for the message that got no answer (a stopped, cut-off answer is dropped). */
    fun retry() {
        if (_state.value.sending || _state.value.items.lastOrNull() !is Problem) return
        _state.update { st ->
            val items = st.items.withoutProblem()
            st.copy(items = if ((items.lastOrNull() as? ChatItem.Answer)?.stopped == true) items.dropLast(1) else items)
        }
        ask()
    }

    /** The reply is stuck: cancel it and ask again for the same message. */
    fun retryStuck() {
        if (!_state.value.sending) return
        call?.cancel()
        call = null
        _state.update { it.copy(sending = false, streaming = "", step = "", stalled = false) }
        ask()
    }

    /** "Try again" under the last answer: drop it and ask for a new one. */
    fun askAgain() {
        if (_state.value.sending || _state.value.items.lastOrNull() !is ChatItem.Answer) return
        _state.update { it.copy(items = it.items.dropLast(1)) }
        if (_state.value.items.lastOrNull() is ChatItem.User) ask()
    }

    /** Cancels the running reply and keeps what was written so far, which Continue can pick up. */
    fun stop() {
        if (!_state.value.sending) return
        call?.cancel()
        val partial = _state.value.streaming.trim()
        if (partial.isNotEmpty()) {
            val cut = ChatItem.Answer(newId(), partial, app.geeg.providers.Provider.ON_PHONE, "stopped", emptyList(), stopped = true)
            _state.update { it.copy(items = it.items + cut) }
        }
        finish(Problem(newId(), Problem.Kind.STOPPED))
    }

    /** Picks a stopped answer up where it was cut off. */
    fun continueAnswer() {
        if (_state.value.sending || !canContinue(_state.value.items)) return
        val items = _state.value.items.withoutProblem()
        val cut = items.last() as ChatItem.Answer
        _state.update { it.copy(items = items.dropLast(1)) }
        ask(continuing = cut)
    }

    fun newChat() {
        call?.cancel()
        call = null
        conversation?.newConversation()
        _state.update { it.copy(items = emptyList(), sending = false, streaming = "") }
    }

    /** "Carry on": keep the earlier conversation and hide the card. */
    fun carryOn() {
        _state.update { it.copy(resume = null) }
    }

    /** "Something else": start fresh; the old conversation stays on file. */
    fun somethingElse() {
        newChat()
        _state.update { it.copy(resume = null) }
    }

    private fun offerResume(lines: List<Line>) {
        val last = lines.lastOrNull() ?: return
        if (now() - last.atMillis < RESUME_AFTER_MILLIS) return
        val topic = lines.lastOrNull { it.message.role == ChatMessage.Role.USER }?.message?.text ?: return
        _state.update { it.copy(resume = topic) }
    }

    private fun remember(message: ChatMessage) {
        conversation?.add(message, Channel.CHAT)?.let { shownLines += it.id }
    }

    private fun itemOfLine(line: Line): ChatItem = when (line.message.role) {
        ChatMessage.Role.USER -> ChatItem.User(newId(), line.message.text)
        ChatMessage.Role.ASSISTANT -> ChatItem.Answer(
            newId(), line.message.text, Provider.ON_PHONE,
            when (line.channel) {
                Channel.CALL -> "voice call"
                Channel.TASK -> "laptop job"
                Channel.CHAT -> ""
            },
            emptyList(),
        )
    }

    /** [continuing]: a stopped answer to carry on from; the new words are added to its text. */
    private fun ask(continuing: ChatItem.Answer? = null) {
        val before = continuing?.text?.let { "$it " } ?: ""
        val messages = _state.value.items.mapNotNull(::messageOf).let { base ->
            if (continuing == null) base else base + ChatMessage(ChatMessage.Role.ASSISTANT, continuing.text) +
                ChatMessage(ChatMessage.Role.USER, CONTINUE_PROMPT)
        }
        val pick = _state.value.pick
        val started = now()
        lastActivity = started
        _state.update { it.copy(sending = true, step = "", workingSince = started, stalled = false, streaming = before.trim()) }
        val written = StringBuilder()
        val stream = AnswerStream { piece ->
            val text = synchronized(written) { written.append(piece).toString() }
            lastActivity = now()
            // A command line is run, not shown, so it is never streamed onto the screen.
            val shown = LocalText.clean(text)
            if (!shown.trimStart('`', '*', ' ').startsWith("CMD")) {
                _state.update { it.copy(streaming = before + shown, step = Steps.WRITING, stalled = false) }
            }
        }
        val progress = Progress { step ->
            lastActivity = now()
            _state.update { if (it.sending) it.copy(step = step, stalled = false) else it }
        }
        call = viewModelScope.launch {
            val watch = launch { watchForStall(started) }
            val item = try {
                itemOf(withContext(stream + progress) { router.send(messages, pick) })
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Problem(newId(), Problem.Kind.UNEXPECTED)
            } finally {
                watch.cancel()
            }
            ensureActive()
            finish(if (continuing != null && item is ChatItem.Answer) item.copy(text = before + item.text) else item)
        }
    }

    @Volatile private var lastActivity = 0L

    /** Marks the reply as stuck when neither a step nor a word has come for [STALL_MILLIS]. */
    private suspend fun watchForStall(started: Long) {
        while (true) {
            kotlinx.coroutines.delay(1_000)
            val quiet = now() - lastActivity >= STALL_MILLIS
            _state.update { if (it.sending && it.workingSince == started && it.stalled != quiet) it.copy(stalled = quiet) else it }
        }
    }

    private fun finish(item: ChatItem) {
        call = null
        if (item is ChatItem.Answer) remember(ChatMessage(ChatMessage.Role.ASSISTANT, item.text))
        _state.update { it.copy(items = it.items + item, sending = false, streaming = "", step = "", stalled = false) }
    }

    private fun itemOf(result: RouteResult): ChatItem = when (result) {
        is RouteResult.Answered ->
            ChatItem.Answer(newId(), result.text, result.provider, result.model, result.attempts)
        RouteResult.NeedsKey -> Problem(newId(), Problem.Kind.NEEDS_KEY)
        is RouteResult.AllFailed -> Problem(newId(), Problem.Kind.ALL_FAILED, result.attempts)
    }

    private fun messageOf(item: ChatItem): ChatMessage? = when (item) {
        is ChatItem.User -> ChatMessage(ChatMessage.Role.USER, item.text)
        is ChatItem.Answer -> ChatMessage(ChatMessage.Role.ASSISTANT, item.text)
        is Problem -> null
    }

    private fun List<ChatItem>.withoutProblem(): List<ChatItem> = filterNot { it is Problem }

    private fun newId(): Long = nextId++

    companion object {
        /** A conversation idle this long counts as something to come back to. */
        const val RESUME_AFTER_MILLIS = 30 * 60 * 1000L

        /** No step and no new word for this long: the reply counts as stuck and Retry is offered. */
        const val STALL_MILLIS = 45_000L

        /** Sent (not shown) when cfg taps Continue on a stopped answer. */
        const val CONTINUE_PROMPT = "Continue your last answer exactly where it stopped. Don't repeat anything you already wrote."

        fun factory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer {
                ChatViewModel(
                    // With the conductor on its rules come first; otherwise this is chatSend, as before.
                    router = { conversation, pick -> container.dotSend(conversation, pick) },
                    spentTodayMicros = container.spendStore.today.map { it.values.sum() },
                    conversation = container.conversation,
                )
            }
        }
    }
}
