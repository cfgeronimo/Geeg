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

private enum class Screen { CHAT, SETTINGS, CALL }

/** The whole app: the chat, and Settings on top of it. The chat keeps its conversation meanwhile. */
@Composable
fun GeegApp(
    chatViewModelFactory: ViewModelProvider.Factory,
    settingsViewModelFactory: ViewModelProvider.Factory,
    callViewModelFactory: ViewModelProvider.Factory? = null,
    /** Goes up by one each time the phone's assistant button (long-press power) opens Geeg: a call starts. */
    assistPresses: Int = 0,
) {
    var screen by rememberSaveable { mutableStateOf(Screen.CHAT) }
    LaunchedEffect(assistPresses) {
        if (assistPresses > 0 && callViewModelFactory != null) screen = Screen.CALL
    }
    GeegTheme {
        when (screen) {
            Screen.CHAT -> ChatRoute(
                viewModel = viewModel(factory = chatViewModelFactory),
                onOpenSettings = { screen = Screen.SETTINGS },
                onStartCall = callViewModelFactory?.let { { screen = Screen.CALL } },
            )
            Screen.SETTINGS -> {
                BackHandler { screen = Screen.CHAT }
                SettingsRoute(
                    viewModel = viewModel(factory = settingsViewModelFactory),
                    onBack = { screen = Screen.CHAT },
                )
            }
            Screen.CALL -> {
                BackHandler { screen = Screen.CHAT }
                if (callViewModelFactory != null) {
                    CallRoute(viewModel = viewModel(factory = callViewModelFactory), onEnd = { screen = Screen.CHAT })
                }
            }
        }
    }
}
