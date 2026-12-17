package app.geeg

import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.mutableIntStateOf
import app.geeg.call.CallViewModel
import app.geeg.ui.GeegApp
import app.geeg.ui.chat.ChatViewModel
import app.geeg.ui.settings.SettingsViewModel

class MainActivity : ComponentActivity() {
    /** Counts presses of the phone's assistant button; each one opens a voice call. */
    private val assistPresses = mutableIntStateOf(0)

    override fun onStart() {
        super.onStart()
        // The wake word's service does not survive an update or reboot; start it again if its switch is on.
        app.geeg.wakeword.WakeWord.resume(this)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
        )
        if (savedInstanceState == null && isAssist(intent)) assistPresses.intValue++
        val container = (application as GeegApplication).container
        setContent {
            GeegApp(
                chatViewModelFactory = ChatViewModel.factory(container),
                settingsViewModelFactory = SettingsViewModel.factory(container),
                callViewModelFactory = CallViewModel.factory(this, container),
                assistPresses = assistPresses.intValue,
                memoryViewModelFactory = app.geeg.ui.mind.MemoryViewModel.factory(container),
                projectsViewModelFactory = app.geeg.ui.mind.ProjectsViewModel.factory(container),
                projectFile = { id, name -> java.io.File(container.projectFolder(id), name) },
                testAgentViewModelFactory = app.geeg.ui.testagent.TestAgentViewModel.factory(container),
            )
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (isAssist(intent)) assistPresses.intValue++
    }

    companion object {
        /**
         * Geeg is the phone's assistant once cfg picks it in Settings > Apps > Default apps >
         * Digital assistant app; then a long-press on power (or the assist gesture) opens a call.
         */
        fun isAssist(intent: Intent?): Boolean =
            intent?.action == Intent.ACTION_ASSIST || intent?.action == Intent.ACTION_VOICE_COMMAND
    }
}
