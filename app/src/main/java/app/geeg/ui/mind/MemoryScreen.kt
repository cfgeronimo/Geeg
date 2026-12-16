package app.geeg.ui.mind

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Add
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.ScrollableTabRow
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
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
import app.geeg.mind.MemoryCategory
import app.geeg.mind.MemoryItem
import app.geeg.mind.MemoryStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/** What the Memory screen shows: one tab per category, plus the tool log. */
data class MemoryUiState(
    val tab: Int = 0,
    val items: List<MemoryItem> = emptyList(),
    val log: List<String> = emptyList(),
    val diagnostics: List<Pair<String, String>> = emptyList(),
)

/** Tabs: everything, each category, then the tool log (read-only). */
val MEMORY_TABS: List<MemoryCategory?> = listOf(null) + MemoryCategory.entries

class MemoryViewModel(
    private val memory: MemoryStore,
    private val diagnostics: () -> List<Pair<String, String>> = { emptyList() },
    private val log: () -> List<String>,
) : ViewModel() {
    private val _state = MutableStateFlow(MemoryUiState())
    val state: StateFlow<MemoryUiState> = _state.asStateFlow()

    init { refresh() }

    fun select(tab: Int) {
        _state.value = _state.value.copy(tab = tab)
        refresh()
    }

    fun save(id: Long?, category: MemoryCategory, text: String) = io {
        val clean = text.trim()
        if (clean.isEmpty()) return@io
        if (id == null) memory.add(category, clean, System.currentTimeMillis()) else memory.update(id, category, clean)
    }

    fun delete(id: Long) = io { memory.forget(id) }

    private fun io(block: () -> Unit) {
        viewModelScope.launch(Dispatchers.IO) {
            runCatching(block)
            load()
        }
    }

    fun refresh() {
        viewModelScope.launch(Dispatchers.IO) { load() }
    }

    private fun load() {
        val tab = _state.value.tab
        if (tab == MEMORY_TABS.size + 1) {
            _state.value = _state.value.copy(diagnostics = runCatching(diagnostics).getOrDefault(emptyList()))
            return
        }
        if (tab == MEMORY_TABS.size) {
            _state.value = _state.value.copy(log = runCatching(log).getOrDefault(emptyList()).reversed())
            return
        }
        val category = MEMORY_TABS[tab]
        val all = runCatching { memory.all() }.getOrDefault(emptyList())
        _state.value = _state.value.copy(
            items = all.filter { category == null || it.category == category }.sortedByDescending { it.at },
        )
    }

    companion object {
        fun factory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer { MemoryViewModel(container.memory, { container.diagnostics.rows() }) { container.phoneTools.log.recent(200) } }
        }
    }
}

@Composable
fun MemoryRoute(viewModel: MemoryViewModel, onBack: () -> Unit) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    MemoryScreen(state, onBack, viewModel::select, viewModel::save, viewModel::delete)
}

/** cfg's view of what Geeg keeps: read, edit, delete with a named confirm, and teach new things. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MemoryScreen(
    state: MemoryUiState,
    onBack: () -> Unit,
    onTab: (Int) -> Unit,
    onSave: (Long?, MemoryCategory, String) -> Unit,
    onDelete: (Long) -> Unit,
) {
    var editing by remember { mutableStateOf<MemoryItem?>(null) }
    var teaching by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf<MemoryItem?>(null) }
    val onLog = state.tab == MEMORY_TABS.size
    val onDiagnostics = state.tab == MEMORY_TABS.size + 1
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Geeg's memory") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
            )
        },
        floatingActionButton = {
            if (!onLog) {
                ExtendedFloatingActionButton(
                    onClick = { teaching = true },
                    icon = { Icon(Icons.Filled.Add, contentDescription = null) },
                    text = { Text("Teach Geeg") },
                )
            }
        },
    ) { padding ->
        Column(Modifier.padding(padding).fillMaxSize()) {
            ScrollableTabRow(selectedTabIndex = state.tab, edgePadding = 8.dp) {
                MEMORY_TABS.forEachIndexed { i, c ->
                    Tab(selected = state.tab == i, onClick = { onTab(i) }, text = { Text(c?.let(::label) ?: "All") })
                }
                Tab(selected = onLog, onClick = { onTab(MEMORY_TABS.size) }, text = { Text("Tool log") })
                Tab(selected = onDiagnostics, onClick = { onTab(MEMORY_TABS.size + 1) }, text = { Text("Diagnostics") })
            }
            if (onDiagnostics) {
                LazyColumn(
                    Modifier.fillMaxSize(),
                    contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    if (state.diagnostics.isEmpty()) item { Text("Reading…") }
                    items(state.diagnostics) { (name, value) ->
                        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(name, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                            Text(value, style = MaterialTheme.typography.bodyLarge)
                        }
                    }
                }
            } else if (onLog) {
                LazyColumn(Modifier.fillMaxSize(), contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp)) {
                    if (state.log.isEmpty()) item { Text("No tools have run yet.") }
                    items(state.log) { line -> LogLine(line) }
                }
            } else {
                LazyColumn(
                    Modifier.fillMaxSize(),
                    contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    if (state.items.isEmpty()) item { Text("Nothing here yet. Tap Teach Geeg, or say \"remember that …\".") }
                    items(state.items, key = { it.id }) { item ->
                        Card(Modifier.fillMaxWidth().clickable { editing = item }) {
                            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                Text(label(item.category) + if (item.uses > 0) " · used ${item.uses}×" else "", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                                Text(item.text, style = MaterialTheme.typography.bodyLarge)
                            }
                        }
                    }
                }
            }
        }
    }
    if (teaching || editing != null) {
        EditDialog(
            item = editing,
            startCategory = editing?.category ?: MEMORY_TABS.getOrNull(state.tab) ?: MemoryCategory.FACT,
            onDismiss = { teaching = false; editing = null },
            onSave = { c, t -> onSave(editing?.id, c, t); teaching = false; editing = null },
            onDelete = editing?.let { e -> { deleting = e; editing = null } },
        )
    }
    deleting?.let { item ->
        AlertDialog(
            onDismissRequest = { deleting = null },
            title = { Text("Forget this?") },
            text = { Text("\"${item.text.take(120)}\" will be removed from Geeg's memory.") },
            confirmButton = { TextButton(onClick = { onDelete(item.id); deleting = null }) { Text("Forget it") } },
            dismissButton = { TextButton(onClick = { deleting = null }) { Text("Keep it") } },
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun EditDialog(
    item: MemoryItem?,
    startCategory: MemoryCategory,
    onDismiss: () -> Unit,
    onSave: (MemoryCategory, String) -> Unit,
    onDelete: (() -> Unit)?,
) {
    var text by remember(item) { mutableStateOf(item?.text.orEmpty()) }
    var category by remember(item) { mutableStateOf(startCategory) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (item == null) "Teach Geeg" else "Edit memory") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedTextField(
                    value = text,
                    onValueChange = { text = it },
                    label = { Text("What Geeg should know") },
                    minLines = 2,
                    modifier = Modifier.fillMaxWidth(),
                )
                Text("Kind", style = MaterialTheme.typography.labelLarge)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    MemoryCategory.entries.forEach { c ->
                        FilterChip(selected = category == c, onClick = { category = c }, label = { Text(label(c)) })
                    }
                }
                if (onDelete != null) TextButton(onClick = onDelete) { Text("Forget this", color = MaterialTheme.colorScheme.error) }
            }
        },
        confirmButton = { TextButton(onClick = { onSave(category, text) }, enabled = text.isNotBlank()) { Text("Save") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun LogLine(line: String) {
    val parts = line.split('\t')
    val time = parts.getOrNull(0)?.toLongOrNull()?.let {
        java.text.DateFormat.getDateTimeInstance(java.text.DateFormat.SHORT, java.text.DateFormat.SHORT).format(java.util.Date(it))
    } ?: ""
    Text(
        "$time  ${parts.getOrNull(1).orEmpty()}  ${parts.getOrNull(2).orEmpty()}  ${parts.getOrNull(3).orEmpty()} ms",
        style = MaterialTheme.typography.bodySmall,
        modifier = Modifier.padding(vertical = 4.dp),
    )
}

fun label(c: MemoryCategory): String = when (c) {
    MemoryCategory.SELF -> "About Geeg"
    MemoryCategory.FACT -> "Facts"
    MemoryCategory.PREFERENCE -> "Preferences"
    MemoryCategory.PERSON -> "People"
    MemoryCategory.SCRIPT -> "Scripts"
    MemoryCategory.DOC -> "Docs"
    MemoryCategory.EVENT -> "Events"
    MemoryCategory.NOTE -> "Notes"
    MemoryCategory.LESSON -> "Lessons"
    MemoryCategory.PLAN -> "Plans"
}
