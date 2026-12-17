package app.geeg.ui.mind

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.webkit.MimeTypeMap
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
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
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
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
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.geeg.AppContainer
import app.geeg.mind.Decision
import app.geeg.mind.Project
import app.geeg.mind.ProjectStore
import app.geeg.mind.ProjectTask
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

data class ProjectsUiState(
    val projects: List<Project> = emptyList(),
    val open: Project? = null,
    val tasks: List<ProjectTask> = emptyList(),
    val decisions: List<Decision> = emptyList(),
    val files: List<File> = emptyList(),
)

class ProjectsViewModel(
    private val store: ProjectStore,
    private val folder: (Long) -> File,
    private val context: Context,
) : ViewModel() {
    private val _state = MutableStateFlow(ProjectsUiState())
    val state: StateFlow<ProjectsUiState> = _state.asStateFlow()

    init { io {} }

    fun open(id: Long?) = io { _state.value = _state.value.copy(open = id?.let { i -> store.projects().firstOrNull { it.id == i } }) }
    fun addProject(name: String) = io { store.addProject(name.trim().replaceFirstChar(Char::uppercase), now()).also { p -> _state.value = _state.value.copy(open = p) } }
    fun addTask(text: String) = io { _state.value.open?.let { store.addTask(it.id, text.trim(), now()) } }
    fun setDone(task: ProjectTask, done: Boolean) = io { store.setDone(task.id, done, now()) }
    fun addDecision(text: String) = io { _state.value.open?.let { store.addDecision(it.id, text.trim(), now()) } }

    /** Copies a file cfg picked into the project's folder (the original is left where it was). */
    fun addFile(uri: Uri) = io {
        val p = _state.value.open ?: return@io
        val name = context.contentResolver.query(uri, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)
            ?.use { c -> if (c.moveToFirst()) c.getString(0) else null } ?: "file-${now()}"
        val target = File(folder(p.id), name.replace('/', '_'))
        context.contentResolver.openInputStream(uri)?.use { input -> target.outputStream().use { input.copyTo(it) } }
    }

    private fun now() = System.currentTimeMillis()

    private fun io(block: () -> Unit) {
        viewModelScope.launch(Dispatchers.IO) {
            runCatching(block)
            val all = runCatching { store.projects() }.getOrDefault(emptyList()).sortedByDescending { it.updatedAt }
            val open = _state.value.open?.let { o -> all.firstOrNull { it.id == o.id } }
            _state.value = ProjectsUiState(
                projects = all,
                open = open,
                tasks = open?.let { runCatching { store.tasks(it.id) }.getOrDefault(emptyList()) }.orEmpty(),
                decisions = open?.let { runCatching { store.decisions(it.id) }.getOrDefault(emptyList()) }.orEmpty(),
                files = open?.let { folder(it.id).listFiles()?.sortedBy { f -> f.name } }.orEmpty(),
            )
        }
    }

    companion object {
        fun factory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
            initializer { ProjectsViewModel(container.projects, container::projectFolder, container.appContext) }
        }
    }
}

/** Opens a project file in another app, read-only, through the app's FileProvider. */
fun openFile(context: Context, file: File) {
    val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", file)
    val type = MimeTypeMap.getSingleton().getMimeTypeFromExtension(file.extension.lowercase()) ?: "*/*"
    val intent = Intent(Intent.ACTION_VIEW).setDataAndType(uri, type).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    runCatching { context.startActivity(Intent.createChooser(intent, file.name).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
}

@Composable
fun ProjectsRoute(viewModel: ProjectsViewModel, openId: Long?, onBack: () -> Unit) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    androidx.compose.runtime.LaunchedEffect(openId) { if (openId != null) viewModel.open(openId) }
    val context = LocalContext.current
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri -> uri?.let(viewModel::addFile) }
    if (state.open == null) {
        ProjectList(state, onBack, viewModel::open, viewModel::addProject)
    } else {
        androidx.activity.compose.BackHandler { viewModel.open(null) }
        ProjectDetail(
            state = state,
            onBack = { viewModel.open(null) },
            onAddTask = viewModel::addTask,
            onDone = viewModel::setDone,
            onDecision = viewModel::addDecision,
            onAddFile = { pick.launch(arrayOf("*/*")) },
            onOpenFile = { openFile(context, it) },
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ProjectList(state: ProjectsUiState, onBack: () -> Unit, onOpen: (Long) -> Unit, onAdd: (String) -> Unit) {
    var adding by remember { mutableStateOf(false) }
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Projects") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
            )
        },
        floatingActionButton = {
            ExtendedFloatingActionButton(onClick = { adding = true }, icon = { Icon(Icons.Filled.Add, null) }, text = { Text("New project") })
        },
    ) { padding ->
        LazyColumn(Modifier.padding(padding).fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (state.projects.isEmpty()) item { Text("No projects yet. Tap New project, or say \"start a project called …\".") }
            items(state.projects, key = { it.id }) { p ->
                Card(Modifier.fillMaxWidth().clickable { onOpen(p.id) }) {
                    Text(p.name, style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(16.dp))
                }
            }
        }
    }
    if (adding) AskText("New project", "Name") { name -> adding = false; if (!name.isNullOrBlank()) onAdd(name) }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ProjectDetail(
    state: ProjectsUiState,
    onBack: () -> Unit,
    onAddTask: (String) -> Unit,
    onDone: (ProjectTask, Boolean) -> Unit,
    onDecision: (String) -> Unit,
    onAddFile: () -> Unit,
    onOpenFile: (File) -> Unit,
) {
    var asking by remember { mutableStateOf<String?>(null) }
    val p = state.open ?: return
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(p.name) },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
            )
        },
    ) { padding ->
        LazyColumn(Modifier.padding(padding).fillMaxSize(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            item { Section("Tasks") { asking = "task" } }
            if (state.tasks.isEmpty()) item { Text("No tasks yet.", color = MaterialTheme.colorScheme.onSurfaceVariant) }
            items(state.tasks, key = { it.id }) { t ->
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth().clickable { onDone(t, !t.done) }) {
                    Checkbox(checked = t.done, onCheckedChange = { onDone(t, it) })
                    Text(t.text, color = if (t.done) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface)
                }
            }
            item { Section("Decisions") { asking = "decision" } }
            if (state.decisions.isEmpty()) item { Text("None yet. Say \"we decided …\".", color = MaterialTheme.colorScheme.onSurfaceVariant) }
            items(state.decisions) { d -> Text("• ${d.text}", modifier = Modifier.padding(vertical = 4.dp)) }
            item { Section("Files", onAdd = onAddFile) }
            if (state.files.isEmpty()) item { Text("No files yet. Add one, and Geeg can link you to it from the chat.", color = MaterialTheme.colorScheme.onSurfaceVariant) }
            items(state.files, key = { it.path }) { f ->
                Text(
                    f.name,
                    color = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.fillMaxWidth().clickable { onOpenFile(f) }.padding(vertical = 10.dp),
                )
            }
        }
    }
    when (asking) {
        "task" -> AskText("New task", "Task") { t -> asking = null; if (!t.isNullOrBlank()) onAddTask(t) }
        "decision" -> AskText("Add a decision", "What was decided") { t -> asking = null; if (!t.isNullOrBlank()) onDecision(t) }
    }
}

@Composable
private fun Section(title: String, onAdd: () -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth().padding(top = 12.dp)) {
        Text(title, style = MaterialTheme.typography.titleMedium, modifier = Modifier.weight(1f))
        OutlinedButton(onClick = onAdd) { Text("Add") }
    }
}

@Composable
private fun AskText(title: String, label: String, onDone: (String?) -> Unit) {
    var text by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = { onDone(null) },
        title = { Text(title) },
        text = { OutlinedTextField(value = text, onValueChange = { text = it }, label = { Text(label) }, singleLine = true) },
        confirmButton = { TextButton(onClick = { onDone(text) }, enabled = text.isNotBlank()) { Text("Add") } },
        dismissButton = { TextButton(onClick = { onDone(null) }) { Text("Cancel") } },
    )
}
