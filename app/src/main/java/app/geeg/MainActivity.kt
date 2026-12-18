package app.geeg

import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.geeg.call.CallViewModel
import app.geeg.ui.DotHome
import app.geeg.ui.GeegApp
import app.geeg.ui.chat.ChatViewModel
import app.geeg.ui.dot.DotViewModel
import app.geeg.ui.settings.SettingsViewModel

class MainActivity : ComponentActivity() {
    /** Counts presses of the phone's assistant button; each one opens a voice call. */
    private val assistPresses = mutableIntStateOf(0)

    /** True while the conductor is on: the app fills the whole screen, with the system bars put away. */
    private var fullScreen = false

    override fun onStart() {
        super.onStart()
        (application as GeegApplication).container.inFront = true
        // The wake word's service does not survive an update or reboot; start it again if its switch is on.
        app.geeg.wakeword.WakeWord.resume(this)
    }

    override fun onStop() {
        (application as GeegApplication).container.inFront = false
        super.onStop()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
        )
        if (savedInstanceState == null && isAssist(intent)) assistPresses.intValue++
        val container = (application as GeegApplication).container
        // The Geegee build opens full screen at once; in Geeg the switch decides, a moment later.
        if (Geegee.ON) setFullScreen(true)
        setContent {
            // Null until the switches have been read, so the app never opens on the wrong home screen.
            val switches by container.assistSettings.settings.collectAsStateWithLifecycle(initialValue = null)
            val assist = switches
            if (assist != null) {
                LaunchedEffect(assist.conductor) { setFullScreen(assist.conductor) }
                GeegApp(
                    chatViewModelFactory = ChatViewModel.factory(container),
                    settingsViewModelFactory = SettingsViewModel.factory(container),
                    callViewModelFactory = CallViewModel.factory(this, container),
                    assistPresses = assistPresses.intValue,
                    memoryViewModelFactory = app.geeg.ui.mind.MemoryViewModel.factory(container),
                    projectsViewModelFactory = app.geeg.ui.mind.ProjectsViewModel.factory(container),
                    projectFile = { id, name -> java.io.File(container.projectFolder(id), name) },
                    testAgentViewModelFactory = app.geeg.ui.testagent.TestAgentViewModel.factory(container),
                    dotHome = if (assist.conductor) DotHome(DotViewModel.factory(container), assist.listenOnOpen) else null,
                )
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (isAssist(intent)) assistPresses.intValue++
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        // The bars come back with a dialog, the keyboard or a swipe; they are put away again when the app has the screen.
        if (hasFocus && fullScreen) setFullScreen(true)
    }

    /** Full screen ("maximised"): the status and navigation bars are hidden and come back for a moment on a swipe. */
    private fun setFullScreen(on: Boolean) {
        fullScreen = on
        val bars = WindowCompat.getInsetsController(window, window.decorView)
        if (on) {
            bars.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            bars.hide(WindowInsetsCompat.Type.systemBars())
        } else {
            bars.show(WindowInsetsCompat.Type.systemBars())
        }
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
