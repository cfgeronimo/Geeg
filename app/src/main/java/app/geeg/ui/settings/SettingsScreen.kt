package app.geeg.ui.settings

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.content.pm.PackageManager
import android.os.Build
import android.view.WindowManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.geeg.R
import app.geeg.wakeword.WakeWord
import app.geeg.local.PhoneModel
import app.geeg.providers.Provider
import app.geeg.spend.Usd

/** Settings with its view model. The window is marked secure while it is shown (no screenshots). */
@Composable
fun SettingsRoute(viewModel: SettingsViewModel, onBack: () -> Unit, onOpenTestAgent: () -> Unit = {}) {
    SecureWindow()
    val state by viewModel.state.collectAsStateWithLifecycle()
    SettingsScreen(
        state = state,
        onBack = onBack,
        onSaveKey = viewModel::saveKey,
        onRemoveKey = viewModel::removeKey,
        onEdit = viewModel::edit,
        onSaveSettings = viewModel::saveSettings,
        onResetToday = viewModel::resetToday,
        onPickPhoneModel = viewModel::pickPhoneModel,
        onPhoneTools = viewModel::setPhoneTools,
        onSmartConversation = viewModel::setSmartConversation,
        onProjectsMemory = viewModel::setProjectsMemory,
        wakeWord = wakeWordSwitch(),
        onLaptopHandoff = viewModel::setLaptopHandoff,
        onMemorySync = viewModel::setMemorySync,
        onTestAgent = viewModel::setTestAgent,
        onOpenTestAgent = onOpenTestAgent,
        onConductor = viewModel::setConductor,
        onListenOnOpen = viewModel::setListenOnOpen,
        onSaveLaptopLink = viewModel::saveLaptopLink,
        onUnlinkLaptop = viewModel::unlinkLaptop,
    )
}

/** The "Hey Geeg" switch: asks for the microphone (and notifications) first, then starts or stops listening. */
@Composable
private fun wakeWordSwitch(): Pair<Boolean, (Boolean) -> Unit> {
    val context = LocalContext.current
    var on by remember { mutableStateOf(WakeWord.isOn(context)) }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted ->
        if (granted[Manifest.permission.RECORD_AUDIO] == true) {
            WakeWord.set(context, true)
            on = true
        }
    }
    return on to { want: Boolean ->
        if (!want) {
            WakeWord.set(context, false)
            on = false
        } else if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED &&
            (Build.VERSION.SDK_INT < 33 || context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
        ) {
            WakeWord.set(context, true)
            on = true
        } else {
            val wanted = buildList {
                add(Manifest.permission.RECORD_AUDIO)
                if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
            }
            ask.launch(wanted.toTypedArray())
        }
    }
}

@Composable
private fun SecureWindow() {
    val activity = LocalContext.current.findActivity() ?: return
    DisposableEffect(activity) {
        activity.window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        onDispose { activity.window.clearFlags(WindowManager.LayoutParams.FLAG_SECURE) }
    }
}

private tailrec fun Context.findActivity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.findActivity()
    else -> null
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(
    state: SettingsUiState,
    onBack: () -> Unit,
    onSaveKey: (Provider, String) -> Unit = { _, _ -> },
    onRemoveKey: (Provider) -> Unit = {},
    onEdit: (Provider, Field, String) -> Unit = { _, _, _ -> },
    onSaveSettings: (Provider) -> Unit = {},
    onResetToday: (Provider) -> Unit = {},
    onPickPhoneModel: (PhoneModel) -> Unit = {},
    onPhoneTools: (Boolean) -> Unit = {},
    onSmartConversation: (Boolean) -> Unit = {},
    onProjectsMemory: (Boolean) -> Unit = {},
    /** The wake word's state and switch; no card when null (tests, previews). */
    wakeWord: Pair<Boolean, (Boolean) -> Unit>? = null,
    onLaptopHandoff: (Boolean) -> Unit = {},
    onMemorySync: (Boolean) -> Unit = {},
    onTestAgent: (Boolean) -> Unit = {},
    onOpenTestAgent: () -> Unit = {},
    onConductor: (Boolean) -> Unit = {},
    onListenOnOpen: (Boolean) -> Unit = {},
    onSaveLaptopLink: (String, String) -> Unit = { _, _ -> },
    onUnlinkLaptop: () -> Unit = {},
) {
    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        topBar = {
            TopAppBar(
                title = { Text(stringResource(R.string.settings_title)) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = stringResource(R.string.back),
                        )
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = MaterialTheme.colorScheme.background,
                ),
            )
        },
    ) { innerPadding ->
        Column(
            Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .imePadding()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            SwitchCard(R.string.conductor_title, R.string.conductor_detail, state.conductor, onConductor)
            if (state.conductor) {
                SwitchCard(R.string.listen_on_open_title, R.string.listen_on_open_detail, state.listenOnOpen, onListenOnOpen)
            }
            PhoneModelCard(state.phone, onPickPhoneModel)
            PhoneToolsCard(state.phoneTools, onPhoneTools)
            SwitchCard(R.string.smart_conversation_title, R.string.smart_conversation_detail, state.smartConversation, onSmartConversation)
            SwitchCard(R.string.projects_memory_title, R.string.projects_memory_detail, state.projectsMemory, onProjectsMemory)
            wakeWord?.let { (on, onChange) ->
                SwitchCard(R.string.wake_title, R.string.wake_detail, on, onChange)
            }
            SwitchCard(R.string.laptop_handoff_title, R.string.laptop_handoff_detail, state.laptopHandoff, onLaptopHandoff)
            SwitchCard(R.string.memory_sync_title, R.string.memory_sync_detail, state.memorySync, onMemorySync)
            SwitchCard(R.string.test_agent_title, R.string.test_agent_detail, state.testAgent, onTestAgent)
            if (state.testAgent) {
                androidx.compose.material3.OutlinedButton(onClick = onOpenTestAgent, modifier = Modifier.fillMaxWidth()) {
                    Text(stringResource(R.string.test_agent_open))
                }
            }
            LaptopLinkCard(state.laptopUrl, state.laptopState, onSaveLaptopLink, onUnlinkLaptop)
            state.cards.forEach { card ->
                ProviderCardView(
                    card = card,
                    onSaveKey = { onSaveKey(card.provider, it) },
                    onRemoveKey = { onRemoveKey(card.provider) },
                    onEdit = { field, text -> onEdit(card.provider, field, text) },
                    onSaveSettings = { onSaveSettings(card.provider) },
                    onResetToday = { onResetToday(card.provider) },
                )
            }
        }
    }
}

@Composable
private fun ProviderCardView(
    card: ProviderCard,
    onSaveKey: (String) -> Unit,
    onRemoveKey: () -> Unit,
    onEdit: (Field, String) -> Unit,
    onSaveSettings: () -> Unit,
    onResetToday: () -> Unit,
) {
    val name = card.provider.displayName
    Card(
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(name, style = MaterialTheme.typography.titleMedium)
            Text(
                stringResource(
                    when (card.keyStatus) {
                        KeyStatus.CHECKING -> R.string.key_checking
                        KeyStatus.SAVED -> R.string.key_saved
                        KeyStatus.NONE -> R.string.key_none
                    },
                ),
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.bodyMedium,
            )

            // The typed key lives here only until Save; it is not saved across rotation on purpose.
            var typedKey by remember { mutableStateOf("") }
            OutlinedTextField(
                value = typedKey,
                onValueChange = { typedKey = it },
                label = { Text(stringResource(R.string.key_field_label, name)) },
                singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(
                    keyboardType = KeyboardType.Password,
                    autoCorrectEnabled = false,
                ),
                modifier = Modifier.fillMaxWidth(),
            )
            if (card.keySaveFailed) {
                Text(
                    stringResource(R.string.key_save_failed),
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = {
                        onSaveKey(typedKey)
                        typedKey = ""
                    },
                    enabled = typedKey.isNotBlank(),
                    modifier = Modifier.heightIn(min = 48.dp),
                ) { Text(stringResource(R.string.save_key)) }
                OutlinedButton(
                    onClick = onRemoveKey,
                    enabled = card.keyStatus == KeyStatus.SAVED,
                    modifier = Modifier.heightIn(min = 48.dp),
                ) { Text(stringResource(R.string.remove_key)) }
            }

            AmountField(card, Field.MODEL_ID, R.string.model_id_label, onEdit, KeyboardType.Ascii)
            AmountField(card, Field.INPUT_PRICE, R.string.input_price_label, onEdit)
            AmountField(card, Field.OUTPUT_PRICE, R.string.output_price_label, onEdit)
            AmountField(card, Field.DAILY_CAP, R.string.daily_cap_label, onEdit)
            Button(
                onClick = onSaveSettings,
                enabled = card.hasUnsavedChanges,
                modifier = Modifier.heightIn(min = 48.dp),
            ) { Text(stringResource(R.string.save_settings, name)) }

            Text(
                stringResource(
                    R.string.spent_of_cap,
                    Usd.format(card.spentTodayMicros),
                    Usd.format(card.saved.dailyCapMicros),
                ),
                style = MaterialTheme.typography.bodyMedium,
            )
            if (card.blocked) {
                Text(
                    stringResource(R.string.blocked_by_cap, name),
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
            TextButton(
                onClick = onResetToday,
                enabled = card.spentTodayMicros > 0,
                modifier = Modifier.heightIn(min = 48.dp),
            ) { Text(stringResource(R.string.reset_today, name)) }
        }
    }
}

@Composable
private fun PhoneToolsCard(on: Boolean, onChange: (Boolean) -> Unit) =
    SwitchCard(R.string.phone_tools_title, R.string.phone_tools_detail, on, onChange)

@Composable
private fun SwitchCard(@androidx.annotation.StringRes title: Int, @androidx.annotation.StringRes detail: Int, on: Boolean, onChange: (Boolean) -> Unit) {
    Card(
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier
                .fillMaxWidth()
                .toggleable(value = on, onValueChange = onChange, role = Role.Switch)
                .padding(16.dp),
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(stringResource(title), style = MaterialTheme.typography.titleMedium)
                Text(
                    stringResource(detail),
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
            Switch(checked = on, onCheckedChange = null, modifier = Modifier.padding(start = 12.dp))
        }
    }
}

@Composable
private fun LaptopLinkCard(linkedUrl: String?, link: app.geeg.laptop.LinkState, onSave: (String, String) -> Unit, onUnlink: () -> Unit) {
    var url by remember { mutableStateOf(linkedUrl ?: app.geeg.laptop.LaptopLink.DEFAULT_URL) }
    var token by remember { mutableStateOf("") }
    Card(
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(stringResource(R.string.laptop_link_title), style = MaterialTheme.typography.titleMedium)
            Text(
                if (linkedUrl != null) stringResource(R.string.laptop_link_linked, linkedUrl) else stringResource(R.string.laptop_link_none),
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.bodyMedium,
            )
            if (linkedUrl != null) {
                Text(
                    stringResource(
                        when (link) {
                            app.geeg.laptop.LinkState.OFF -> R.string.laptop_state_off
                            app.geeg.laptop.LinkState.WIFI -> R.string.laptop_state_wifi
                            app.geeg.laptop.LinkState.USB -> R.string.laptop_state_usb
                            app.geeg.laptop.LinkState.RECONNECTING -> R.string.laptop_state_reconnecting
                        },
                    ),
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
            OutlinedTextField(
                value = url,
                onValueChange = { url = it },
                label = { Text(stringResource(R.string.laptop_link_url)) },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = token,
                onValueChange = { token = it },
                label = { Text(stringResource(R.string.laptop_link_token)) },
                singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
                modifier = Modifier.fillMaxWidth(),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = { onSave(url, token); token = "" }, enabled = token.isNotBlank()) {
                    Text(stringResource(R.string.laptop_link_save))
                }
                if (linkedUrl != null) {
                    OutlinedButton(onClick = onUnlink) { Text(stringResource(R.string.laptop_link_unlink)) }
                }
            }
        }
    }
}

@Composable
private fun PhoneModelCard(phone: PhoneModelState, onPick: (PhoneModel) -> Unit) {
    Card(
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(stringResource(R.string.phone_model_title), style = MaterialTheme.typography.titleMedium)
            Text(
                stringResource(R.string.phone_model_detail),
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.bodyMedium,
            )
            PhoneModel.entries.forEach { model ->
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(min = 48.dp)
                        .selectable(
                            selected = model == phone.selected,
                            onClick = { onPick(model) },
                            role = Role.RadioButton,
                        ),
                ) {
                    RadioButton(selected = model == phone.selected, onClick = null)
                    Column(Modifier.padding(start = 12.dp)) {
                        Text(model.displayName, style = MaterialTheme.typography.bodyLarge)
                        Text(
                            stringResource(
                                if (model in phone.present) R.string.phone_model_present else R.string.phone_model_missing,
                                model.approxGigabytes,
                            ),
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
            }
            if (phone.folder.isNotEmpty()) {
                Text(
                    stringResource(R.string.phone_model_folder, phone.folder),
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
        }
    }
}

@Composable
private fun AmountField(
    card: ProviderCard,
    field: Field,
    label: Int,
    onEdit: (Field, String) -> Unit,
    keyboardType: KeyboardType = KeyboardType.Decimal,
) {
    val text = when (field) {
        Field.MODEL_ID -> card.form.modelId
        Field.INPUT_PRICE -> card.form.inputPrice
        Field.OUTPUT_PRICE -> card.form.outputPrice
        Field.DAILY_CAP -> card.form.dailyCap
    }
    val invalid = field in card.invalid
    OutlinedTextField(
        value = text,
        onValueChange = { onEdit(field, it) },
        label = { Text(stringResource(label, card.provider.displayName)) },
        singleLine = true,
        isError = invalid,
        supportingText = if (invalid) {
            {
                Text(
                    stringResource(
                        if (field == Field.MODEL_ID) R.string.error_model_id else R.string.error_amount,
                    ),
                )
            }
        } else {
            null
        },
        keyboardOptions = KeyboardOptions(keyboardType = keyboardType, autoCorrectEnabled = false),
        modifier = Modifier.fillMaxWidth(),
    )
}
