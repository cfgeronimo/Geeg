package app.geeg

import android.graphics.Color
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import app.geeg.call.CallViewModel
import app.geeg.ui.GeegApp
import app.geeg.ui.chat.ChatViewModel
import app.geeg.ui.settings.SettingsViewModel

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
        )
        val container = (application as GeegApplication).container
        setContent {
            GeegApp(
                chatViewModelFactory = ChatViewModel.factory(container),
                settingsViewModelFactory = SettingsViewModel.factory(container),
                callViewModelFactory = CallViewModel.factory(this, container),
                memoryViewModelFactory = app.geeg.ui.mind.MemoryViewModel.factory(container),
                projectsViewModelFactory = app.geeg.ui.mind.ProjectsViewModel.factory(container),
                projectFile = { id, name -> java.io.File(container.projectFolder(id), name) },
            )
        }
    }
}
