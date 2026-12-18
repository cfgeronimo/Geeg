package app.geeg.ui

import androidx.activity.compose.BackHandler
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewmodel.compose.viewModel
import app.geeg.call.CallRoute
import app.geeg.ui.chat.ChatRoute
import app.geeg.ui.settings.SettingsRoute
import app.geeg.ui.theme.GeegTheme

private enum class Screen { CHAT, SETTINGS, CALL, MEMORY, PROJECTS, TEST_AGENT, DOT }

/**
 * The conductor's screen as the app's home (the "Conductor" switch, on in the Geegee build): the
 * thread with Geegee replaces the chat as the first screen, and calls run on it.
 */
data class DotHome(
    val viewModelFactory: ViewModelProvider.Factory,
    /** Start a call as soon as the app opens. */
    val listenOnOpen: Boolean,
)

/** The whole app: the chat, and Settings on top of it. The chat keeps its conversation meanwhile. */
@Composable
fun GeegApp(
    chatViewModelFactory: ViewModelProvider.Factory,
    settingsViewModelFactory: ViewModelProvider.Factory,
    callViewModelFactory: ViewModelProvider.Factory? = null,
    /** Goes up by one each time the phone's assistant button (long-press power) opens Geeg: a call starts. */
    assistPresses: Int = 0,
    memoryViewModelFactory: ViewModelProvider.Factory? = null,
    projectsViewModelFactory: ViewModelProvider.Factory? = null,
    projectFile: (Long, String) -> java.io.File = { _, n -> java.io.File(n) },
    testAgentViewModelFactory: ViewModelProvider.Factory? = null,
    /** Set while the conductor is on; null keeps the chat as the home screen, as before. */
    dotHome: DotHome? = null,
) {
    val conductor = dotHome != null && callViewModelFactory != null
    val home = if (conductor) Screen.DOT else Screen.CHAT
    var screen by rememberSaveable { mutableStateOf(home) }
    // The switch was flipped in Settings: the home screen changes with it once Settings is left.
    LaunchedEffect(home) { if (screen == Screen.CHAT || screen == Screen.DOT) screen = home }
    LaunchedEffect(assistPresses) {
        if (assistPresses > 0 && callViewModelFactory != null) screen = if (conductor) Screen.DOT else Screen.CALL
    }
    var projectId by rememberSaveable { mutableStateOf<Long?>(null) }
    val context = androidx.compose.ui.platform.LocalContext.current
    /** Links Geeg puts in its answers: geeg://memory, geeg://projects, geeg://project/<id>, geeg://file/<id>/<name>. */
    val openLink: (String) -> Unit = { link ->
        val parts = link.removePrefix("geeg://").split('/')
        // A web page (a result's page, a key page): the phone's browser.
        if (link.startsWith("https://") || link.startsWith("http://")) {
            runCatching {
                context.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse(link)).addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
            }
        } else when (parts.firstOrNull()) {
            "memory" -> if (memoryViewModelFactory != null) screen = Screen.MEMORY
            "testagent" -> if (testAgentViewModelFactory != null) screen = Screen.TEST_AGENT
            "projects" -> if (projectsViewModelFactory != null) { projectId = null; screen = Screen.PROJECTS }
            "project" -> if (projectsViewModelFactory != null) { projectId = parts.getOrNull(1)?.toLongOrNull(); screen = Screen.PROJECTS }
            "file" -> {
                val id = parts.getOrNull(1)?.toLongOrNull()
                val name = parts.drop(2).joinToString("/").let { android.net.Uri.decode(it) }
                if (id != null && name.isNotBlank()) app.geeg.ui.mind.openFile(context, projectFile(id, name))
            }
        }
    }
    GeegTheme {
        when (screen) {
            Screen.CHAT -> ChatRoute(
                viewModel = viewModel(factory = chatViewModelFactory),
                onOpenSettings = { screen = Screen.SETTINGS },
                onStartCall = callViewModelFactory?.let { { screen = Screen.CALL } },
                onOpenLink = openLink,
            )
            Screen.DOT -> {
                if (dotHome != null && callViewModelFactory != null) {
                    app.geeg.ui.dot.DotRoute(
                        chat = viewModel(factory = chatViewModelFactory),
                        call = viewModel(factory = callViewModelFactory),
                        dot = viewModel(factory = dotHome.viewModelFactory),
                        listenOnOpen = dotHome.listenOnOpen,
                        assistPresses = assistPresses,
                        onOpenSettings = { screen = Screen.SETTINGS },
                        onOpenMemory = memoryViewModelFactory?.let { { screen = Screen.MEMORY } },
                        onOpenProjects = projectsViewModelFactory?.let { { projectId = null; screen = Screen.PROJECTS } },
                        onOpenLink = openLink,
                    )
                }
            }
            Screen.SETTINGS -> {
                BackHandler { screen = home }
                SettingsRoute(
                    viewModel = viewModel(factory = settingsViewModelFactory),
                    onBack = { screen = home },
                    onOpenTestAgent = { if (testAgentViewModelFactory != null) screen = Screen.TEST_AGENT },
                )
            }
            Screen.TEST_AGENT -> {
                BackHandler { screen = Screen.SETTINGS }
                if (testAgentViewModelFactory != null) {
                    app.geeg.ui.testagent.TestAgentRoute(viewModel(factory = testAgentViewModelFactory), onBack = { screen = Screen.SETTINGS })
                }
            }
            Screen.MEMORY -> {
                BackHandler { screen = home }
                if (memoryViewModelFactory != null) {
                    app.geeg.ui.mind.MemoryRoute(viewModel(factory = memoryViewModelFactory), onBack = { screen = home })
                }
            }
            Screen.PROJECTS -> {
                BackHandler { screen = home }
                if (projectsViewModelFactory != null) {
                    app.geeg.ui.mind.ProjectsRoute(viewModel(factory = projectsViewModelFactory), projectId, onBack = { screen = home })
                }
            }
            Screen.CALL -> {
                BackHandler { screen = home }
                if (callViewModelFactory != null) {
                    CallRoute(viewModel = viewModel(factory = callViewModelFactory), onEnd = { screen = home })
                }
            }
        }
    }
}
