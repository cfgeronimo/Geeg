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
import app.geeg.providers.Provider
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
                    val fromCall = fresh.filter { it.channel == Channel.CALL || !started }.map(::itemOfLine)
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

    /** Asks again for the message that got no answer. */
    fun retry() {
        if (_state.value.sending || _state.value.items.lastOrNull() !is Problem) return
        _state.update { it.copy(items = it.items.withoutProblem()) }
        ask()
    }

    /** Cancels the running call. No other provider is tried. */
    fun stop() {
        if (!_state.value.sending) return
        call?.cancel()
        finish(Problem(newId(), Problem.Kind.STOPPED))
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
            newId(), line.message.text, Provider.ON_PHONE, if (line.channel == Channel.CALL) "voice call" else "", emptyList(),
        )
    }

    private fun ask() {
        val messages = _state.value.items.mapNotNull(::messageOf)
        val pick = _state.value.pick
        _state.update { it.copy(sending = true) }
        val written = StringBuilder()
        val stream = AnswerStream { piece ->
            val text = synchronized(written) { written.append(piece).toString() }
            // A command line is run, not shown, so it is never streamed onto the screen.
            val shown = LocalText.clean(text)
            if (!shown.trimStart('`', '*', ' ').startsWith("CMD")) _state.update { it.copy(streaming = shown) }
        }
        call = viewModelScope.launch {
            val item = try {
                itemOf(withContext(stream) { router.send(messages, pick) })
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Problem(newId(), Problem.Kind.UNEXPECTED)
            }
            ensureActive()
            finish(item)
        }
    }

    private fun finish(item: ChatItem) {
        call = null
        if (item is ChatItem.Answer) remember(ChatMessage(ChatMessage.Role.ASSISTANT, item.text))
        _state.update { it.copy(items = it.items + item, sending = false, streaming = "") }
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

        fun factory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer {
                ChatViewModel(
                    router = { conversation, pick -> container.phoneTools.send(conversation, pick) },
                    spentTodayMicros = container.spendStore.today.map { it.values.sum() },
                    conversation = container.conversation,
                )
            }
        }
    }
}
