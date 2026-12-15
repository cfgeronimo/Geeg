package app.geeg.ui.chat

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.geeg.AppContainer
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
) : ViewModel() {

    private val _state = MutableStateFlow(ChatUiState())
    val state: StateFlow<ChatUiState> = _state.asStateFlow()

    private var call: Job? = null
    private var nextId = 0L

    init {
        viewModelScope.launch {
            spentTodayMicros.collect { micros -> _state.update { it.copy(spentTodayMicros = micros) } }
        }
    }

    /** Sets the model chip. Null is Auto. */
    fun pick(provider: Provider?) {
        _state.update { it.copy(pick = provider) }
    }

    fun send(text: String) {
        val message = text.trim()
        if (message.isEmpty() || _state.value.sending) return
        _state.update { it.copy(items = it.items.withoutProblem() + ChatItem.User(newId(), message)) }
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
        _state.update { it.copy(items = emptyList(), sending = false) }
    }

    private fun ask() {
        val conversation = _state.value.items.mapNotNull(::messageOf)
        val pick = _state.value.pick
        _state.update { it.copy(sending = true) }
        call = viewModelScope.launch {
            val item = try {
                itemOf(router.send(conversation, pick))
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
        _state.update { it.copy(items = it.items + item, sending = false) }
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
        fun factory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer {
                ChatViewModel(
                    router = { conversation, pick -> container.phoneTools.send(conversation, pick) },
                    spentTodayMicros = container.spendStore.today.map { it.values.sum() },
                )
            }
        }
    }
}
