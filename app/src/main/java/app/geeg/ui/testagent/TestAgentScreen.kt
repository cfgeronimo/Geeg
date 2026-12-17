package app.geeg.ui.testagent

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.geeg.AppContainer
import app.geeg.testagent.TestAgentClient
import app.geeg.testagent.TestAgentClient.Event
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** One line of the test chat. */
sealed interface AgentLine {
    data class You(val text: String) : AgentLine
    data class Agent(val text: String) : AgentLine
    data class Step(val id: String, val label: String, val done: Boolean = false, val ok: Boolean = true, val summary: String = "") : AgentLine
    data class Ask(val card: TestAgentClient.Card) : AgentLine
    data class Note(val text: String, val error: Boolean = false) : AgentLine
}

data class TestAgentUiState(
    val lines: List<AgentLine> = emptyList(),
    val busy: Boolean = false,
    val chat: Long? = null,
)

class TestAgentViewModel(private val client: TestAgentClient) : ViewModel() {
    private val _state = MutableStateFlow(TestAgentUiState())
    val state: StateFlow<TestAgentUiState> = _state.asStateFlow()
    private var job: Job? = null

    fun send(text: String) {
        val said = text.trim()
        if (said.isEmpty() || _state.value.busy) return
        _state.update { it.copy(lines = it.lines + AgentLine.You(said), busy = true) }
        job = viewModelScope.launch(Dispatchers.IO) {
            val chat = _state.value.chat ?: client.newChat { why -> add(AgentLine.Note(why, error = true)) }
            if (chat == null) {
                _state.update { it.copy(busy = false) }
                return@launch
            }
            _state.update { it.copy(chat = chat) }
            client.send(chat, said) { event -> _state.update { it.copy(lines = apply(it.lines, event)) } }
            _state.update { it.copy(busy = false) }
        }
    }

    fun stop() {
        val chat = _state.value.chat ?: return
        job?.cancel()
        viewModelScope.launch(Dispatchers.IO) { client.stop(chat) }
        _state.update { it.copy(busy = false, lines = it.lines + AgentLine.Note("Stopped.")) }
    }

    fun newChat() {
        if (_state.value.busy) return
        _state.value = TestAgentUiState()
    }

    fun answer(card: TestAgentClient.Card, yes: Boolean) {
        viewModelScope.launch(Dispatchers.IO) {
            val now = client.answer(card.id, yes)
            if (now == null) {
                add(AgentLine.Note("Couldn't send that answer to the laptop. Try again.", error = true))
                return@launch
            }
            _state.update { s -> s.copy(lines = s.lines.map { if (it is AgentLine.Ask && it.card.id == card.id) AgentLine.Ask(now) else it }) }
        }
    }

    private fun add(line: AgentLine) = _state.update { it.copy(lines = it.lines + line) }

    companion object {
        /** Folds one event of the answer into the chat lines: text joins the answer being written. */
        fun apply(lines: List<AgentLine>, event: Event): List<AgentLine> = when (event) {
            is Event.Text -> {
                val last = lines.lastOrNull()
                if (last is AgentLine.Agent) lines.dropLast(1) + AgentLine.Agent(last.text + event.text) else lines + AgentLine.Agent(event.text)
            }
            is Event.Tool -> lines + AgentLine.Step(event.id, event.label)
            is Event.ToolDone -> lines.map { if (it is AgentLine.Step && it.id == event.id) it.copy(done = true, ok = event.ok, summary = event.summary) else it }
            is Event.Approval -> lines + AgentLine.Ask(event.card)
            is Event.Note -> lines + AgentLine.Note(event.text)
            is Event.Error -> lines + AgentLine.Note(event.message, error = true)
            is Event.Done -> lines + AgentLine.Note("Answered by ${event.label}" + if (event.costUsd > 0) String.format(java.util.Locale.US, ", \$%.3f", event.costUsd) else "")
        }

        fun factory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer { TestAgentViewModel(container.testAgent) }
        }
    }
}

@Composable
fun TestAgentRoute(viewModel: TestAgentViewModel, onBack: () -> Unit) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    TestAgentScreen(state, onBack, viewModel::send, viewModel::stop, viewModel::newChat, viewModel::answer)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TestAgentScreen(
    state: TestAgentUiState,
    onBack: () -> Unit,
    onSend: (String) -> Unit,
    onStop: () -> Unit,
    onNewChat: () -> Unit,
    onAnswer: (TestAgentClient.Card, Boolean) -> Unit,
) {
    var input by remember { mutableStateOf("") }
    val list = rememberLazyListState()
    LaunchedEffect(state.lines.size, (state.lines.lastOrNull() as? AgentLine.Agent)?.text?.length) {
        if (state.lines.isNotEmpty()) list.animateScrollToItem(state.lines.size - 1)
    }
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Test agent (laptop)") },
                navigationIcon = {
                    IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") }
                },
                actions = { TextButton(onClick = onNewChat, enabled = !state.busy) { Text("New chat") } },
            )
        },
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding).imePadding()) {
            LazyColumn(
                state = list,
                modifier = Modifier.weight(1f).fillMaxWidth().padding(horizontal = 12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (state.lines.isEmpty()) {
                    item {
                        Text(
                            "The same testing agent as on the laptop, with its key kept there. Ask it to run a test, read a report or plan a batch.",
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(vertical = 16.dp),
                        )
                    }
                }
                itemsIndexed(state.lines) { _, line -> LineView(line, onAnswer) }
            }
            Row(
                Modifier.fillMaxWidth().padding(12.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = input,
                    onValueChange = { input = it },
                    modifier = Modifier.weight(1f),
                    placeholder = { Text("Message the test agent") },
                    maxLines = 5,
                )
                if (state.busy) {
                    OutlinedButton(onClick = onStop) { Text("Stop") }
                } else {
                    Button(onClick = { onSend(input); input = "" }, enabled = input.isNotBlank()) { Text("Send") }
                }
            }
        }
    }
}

@Composable
private fun LineView(line: AgentLine, onAnswer: (TestAgentClient.Card, Boolean) -> Unit) {
    when (line) {
        is AgentLine.You -> Text(
            line.text,
            modifier = Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.primaryContainer, RoundedCornerShape(12.dp)).padding(12.dp),
            color = MaterialTheme.colorScheme.onPrimaryContainer,
        )
        is AgentLine.Agent -> Text(line.text, modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp))
        is AgentLine.Step -> Text(
            (if (!line.done) "… " else if (line.ok) "✓ " else "✗ ") + line.label + if (line.summary.isNotBlank()) ": ${line.summary}" else "",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        is AgentLine.Note -> Text(
            line.text,
            style = MaterialTheme.typography.bodySmall,
            color = if (line.error) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
        )
        is AgentLine.Ask -> Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(line.card.label + "?", style = MaterialTheme.typography.titleSmall)
                Text(line.card.what)
                if (line.card.why.isNotBlank()) Text("Why: ${line.card.why}", style = MaterialTheme.typography.bodySmall)
                if (line.card.open) {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = { onAnswer(line.card, true) }) { Text("Yes") }
                        OutlinedButton(onClick = { onAnswer(line.card, false) }) { Text("No") }
                    }
                } else {
                    Text(
                        (if (line.card.status == "yes") "You said yes." else "You said no.") + if (line.card.result.isNotBlank()) " ${line.card.result}" else "",
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
        }
    }
}
