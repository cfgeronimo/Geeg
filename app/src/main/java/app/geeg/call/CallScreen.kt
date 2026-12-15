package app.geeg.call

import android.Manifest
import android.content.pm.PackageManager
import android.view.WindowManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.geeg.R

/** The live call: asks for the microphone, keeps the screen on, and ends when left. */
@Composable
fun CallRoute(viewModel: CallViewModel, onEnd: () -> Unit) {
    val context = LocalContext.current
    val state by viewModel.state.collectAsStateWithLifecycle()
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) viewModel.start()
    }
    LaunchedEffect(Unit) {
        val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        if (granted) viewModel.start() else permission.launch(Manifest.permission.RECORD_AUDIO)
    }
    val activity = context as? android.app.Activity
    DisposableEffect(Unit) {
        activity?.window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        onDispose {
            activity?.window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            viewModel.end()
        }
    }
    CallScreen(
        state,
        onEnd = {
            viewModel.end()
            onEnd()
        },
        onKokoro = viewModel::useKokoro,
        onSoniqo = viewModel::useSoniqo,
    )
}

@Composable
fun CallScreen(
    state: CallUiState,
    onEnd: () -> Unit,
    onKokoro: (Boolean) -> Unit = {},
    onSoniqo: (Boolean) -> Unit = {},
) {
    Column(
        Modifier
            .fillMaxSize()
            .padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        val status = when {
            state.problem != null -> state.problem
            !state.active -> stringResource(R.string.call_starting)
            state.call.phase == CallPhase.LISTENING -> stringResource(R.string.call_listening)
            state.call.phase == CallPhase.THINKING -> stringResource(R.string.call_thinking)
            else -> stringResource(R.string.call_speaking)
        }
        Text(status, style = MaterialTheme.typography.headlineSmall, textAlign = TextAlign.Center)
        Spacer(Modifier.height(24.dp))
        if (state.call.heard.isNotEmpty()) {
            Text(
                state.call.heard,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
            Spacer(Modifier.height(16.dp))
        }
        if (state.call.said.isNotEmpty()) {
            Text(state.call.said, fontFamily = FontFamily.Serif, textAlign = TextAlign.Center)
        }
        Spacer(Modifier.height(48.dp))
        Button(
            onClick = onEnd,
            colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
            modifier = Modifier.heightIn(min = 56.dp),
        ) { Text(stringResource(R.string.call_end)) }
        if (state.kokoroAvailable) {
            Spacer(Modifier.height(24.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    stringResource(R.string.call_kokoro),
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.weight(1f, fill = false),
                )
                Spacer(Modifier.width(12.dp))
                Switch(checked = state.kokoro, onCheckedChange = onKokoro)
            }
        }
        Spacer(Modifier.height(12.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                stringResource(R.string.call_soniqo),
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.weight(1f, fill = false),
            )
            Spacer(Modifier.width(12.dp))
            Switch(checked = state.soniqo, onCheckedChange = onSoniqo)
        }
    }
}
