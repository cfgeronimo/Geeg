package app.geeg.tools

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.Environment
import android.os.StatFs
import android.os.SystemClock
import android.provider.AlarmClock
import android.provider.Settings
import android.view.KeyEvent
import java.util.concurrent.TimeUnit

/**
 * Runs `su -c` with a **fixed** command. Nothing built from speech or a model reaches the shell:
 * the only variable parts are a package name (checked against a strict pattern) and numbers.
 */
object RootShell {
    private val packageName = Regex("""^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z0-9_]+)+$""")

    fun run(command: String, timeoutSeconds: Long = 5): Boolean {
        var p: Process? = null
        return try {
            p = ProcessBuilder("su", "-c", command).redirectErrorStream(true).start()
            p.inputStream.close()
            val done = p.waitFor(timeoutSeconds, TimeUnit.SECONDS)
            // A step that overruns is stopped, not left running behind a "failed".
            if (!done) p.destroyForcibly()
            done && p.exitValue() == 0
        } catch (e: Exception) {
            p?.destroyForcibly()
            false
        }
    }

    fun forceStop(pkg: String): Boolean = packageName.matches(pkg) && run("am force-stop $pkg")
    fun wifi(on: Boolean) = run("svc wifi ${if (on) "enable" else "disable"}")
    fun bluetooth(on: Boolean) = run("svc bluetooth ${if (on) "enable" else "disable"}")
    fun dnd(on: Boolean) = run("cmd notification set_dnd ${if (on) "priority" else "off"}")
    fun airplane(on: Boolean) = run("cmd connectivity airplane-mode ${if (on) "enable" else "disable"}")
    private val grantable = setOf(
        "android.permission.ACCESS_COARSE_LOCATION", "android.permission.READ_CALENDAR", "android.permission.WRITE_CALENDAR",
        "android.permission.READ_CONTACTS", "android.permission.CALL_PHONE", "android.permission.SEND_SMS",
        "com.termux.permission.RUN_COMMAND",
    )

    /**
     * The package this app is installed as: "app.geeg", or "app.geegee" for the Geegee build of the
     * same code. Set from the running app by [app.geeg.RootGrants.apply] before anything below runs,
     * so one build never changes the other's grants. The classes keep the name app.geeg in both.
     */
    @Volatile var pkg = "app.geeg"
        set(value) { if (packageName.matches(value)) field = value }

    /** Grants Geeg one of its own declared permissions through root, so there is no prompt to tap. */
    fun grant(permission: String) = permission in grantable && run("pm grant $pkg $permission")

    /**
     * True while the Phone tools switch is on ([app.geeg.RootGrants.apply] keeps it in step). The two
     * calls below only turn access back on while it is: with the switch off, reading "what's playing"
     * used to re-enable the notification listener behind cfg's back.
     */
    @Volatile var toolsOn = false

    /** Turns on Geeg's notification listener (read notifications, see what's playing). */
    fun allowListener() = toolsOn && run("cmd notification allow_listener $pkg/app.geeg.tools.GeegNotificationListener")

    /** "All files" access for the file tools (read only in Geeg's code). */
    fun allFiles() = run("appops set --uid $pkg MANAGE_EXTERNAL_STORAGE allow")

    /** Adds Geeg's screen reader to the enabled accessibility services, keeping the others. */
    fun allowAccessibility() = toolsOn && run(
        "s=\$(settings get secure enabled_accessibility_services); c=$pkg/app.geeg.tools.GeegAccessibility; " +
            "case \"\$s\" in *\$c*) ;; null|'') settings put secure enabled_accessibility_services \$c ;; " +
            "*) settings put secure enabled_accessibility_services \"\$s:\$c\" ;; esac; settings put secure accessibility_enabled 1",
    )

    fun brightness(level0to255: Int) = run("settings put system screen_brightness_mode 0 && settings put system screen_brightness ${level0to255.coerceIn(0, 255)}")
}

class AndroidAlarms(private val context: Context) : Alarms {
    override fun setTimer(seconds: Long, label: String?) = start(
        Intent(AlarmClock.ACTION_SET_TIMER)
            .putExtra(AlarmClock.EXTRA_LENGTH, seconds.toInt())
            .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
            .apply { label?.let { putExtra(AlarmClock.EXTRA_MESSAGE, it) } },
    )

    override fun setAlarm(hour: Int, minute: Int, label: String?) = start(
        Intent(AlarmClock.ACTION_SET_ALARM)
            .putExtra(AlarmClock.EXTRA_HOUR, hour)
            .putExtra(AlarmClock.EXTRA_MINUTES, minute)
            .putExtra(AlarmClock.EXTRA_SKIP_UI, true)
            .apply { label?.let { putExtra(AlarmClock.EXTRA_MESSAGE, it) } },
    )

    override fun showAlarms() = start(Intent(AlarmClock.ACTION_SHOW_ALARMS))

    private fun start(intent: Intent) {
        context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }
}

class AndroidApps(
    private val context: Context,
    /** The app that plays music (the agent's choice), for "open music". */
    private val music: () -> InstalledApp? = { null },
) : Apps {
    /**
     * The phone's own app for a kind of thing. Android knows its mail app, browser, gallery and so on
     * by category; the SMS app and the dialer have their own settings.
     */
    override fun defaultFor(kind: String): InstalledApp? {
        val pm = context.packageManager
        fun of(intent: Intent): String? =
            // With several apps and no default Android answers with its own chooser: then the first real one.
            pm.resolveActivity(intent, android.content.pm.PackageManager.MATCH_DEFAULT_ONLY)?.activityInfo?.packageName
                ?.takeIf { it != "android" && !it.contains("resolver", ignoreCase = true) }
                ?: pm.queryIntentActivities(intent, 0).firstOrNull()?.activityInfo?.packageName
        fun category(c: String) = of(Intent.makeMainSelectorActivity(Intent.ACTION_MAIN, c))
        val pkg = runCatching {
            when (kind) {
                "EMAIL" -> category(Intent.CATEGORY_APP_EMAIL)
                "BROWSER" -> of(Intent(Intent.ACTION_VIEW, android.net.Uri.parse("https://example.com")).addCategory(Intent.CATEGORY_BROWSABLE))
                "MUSIC" -> music()?.packageName ?: category(Intent.CATEGORY_APP_MUSIC)
                "MESSAGES" -> android.provider.Telephony.Sms.getDefaultSmsPackage(context) ?: category(Intent.CATEGORY_APP_MESSAGING)
                "PHOTOS" -> category(Intent.CATEGORY_APP_GALLERY)
                "CAMERA" -> of(Intent(android.provider.MediaStore.INTENT_ACTION_STILL_IMAGE_CAMERA))
                "MAPS" -> category(Intent.CATEGORY_APP_MAPS)
                "CALCULATOR" -> category(Intent.CATEGORY_APP_CALCULATOR)
                "CALENDAR" -> category(Intent.CATEGORY_APP_CALENDAR)
                "CONTACTS" -> category(Intent.CATEGORY_APP_CONTACTS)
                "FILES" -> category(Intent.CATEGORY_APP_FILES)
                "CLOCK" -> of(Intent(AlarmClock.ACTION_SHOW_ALARMS))
                "PHONE" -> context.getSystemService(android.telecom.TelecomManager::class.java)?.defaultDialerPackage
                "SETTINGS" -> of(Intent(Settings.ACTION_SETTINGS))
                "APP_STORE" -> of(Intent(Intent.ACTION_VIEW, android.net.Uri.parse("market://details?id=${context.packageName}")))
                else -> null
            }
        }.getOrNull() ?: return null
        return installed().firstOrNull { it.packageName == pkg }
            ?: runCatching { InstalledApp(pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)).toString(), pkg) }.getOrNull()
    }

    override fun installed(): List<InstalledApp> {
        val pm = context.packageManager
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        return pm.queryIntentActivities(launcher, 0)
            .map { InstalledApp(it.loadLabel(pm).toString(), it.activityInfo.packageName) }
            .distinctBy { it.packageName }
    }

    override fun launch(packageName: String): Boolean {
        val intent = context.packageManager.getLaunchIntentForPackage(packageName) ?: return false
        context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        return true
    }

    override fun forceStop(packageName: String) = RootShell.forceStop(packageName)
}

class AndroidDevice(private val context: Context) : Device {
    private val audio get() = context.getSystemService(AudioManager::class.java)

    override fun toggle(setting: String, on: Boolean): Boolean = when (setting) {
        "wifi" -> RootShell.wifi(on)
        "bluetooth" -> RootShell.bluetooth(on)
        "dnd" -> RootShell.dnd(on)
        "airplane" -> RootShell.airplane(on)
        "flashlight" -> torch(on)
        else -> false
    }

    private fun torch(on: Boolean): Boolean {
        val cm = context.getSystemService(CameraManager::class.java) ?: return false
        val id = cm.cameraIdList.firstOrNull { cm.getCameraCharacteristics(it).get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true }
            ?: return false
        cm.setTorchMode(id, on)
        return true
    }

    override fun level(setting: String, percent: Int?, step: Int): Int? = when (setting) {
        "volume" -> {
            val am = audio
            val max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
            val cur = am.getStreamVolume(AudioManager.STREAM_MUSIC)
            val target = percent?.let { Math.round(it / 100f * max) } ?: (cur + step * maxOf(1, max / 10))
            am.setStreamVolume(AudioManager.STREAM_MUSIC, target.coerceIn(0, max), 0)
            Math.round(am.getStreamVolume(AudioManager.STREAM_MUSIC) * 100f / max)
        }
        "brightness" -> {
            val cr = context.contentResolver
            val cur = Settings.System.getInt(cr, Settings.System.SCREEN_BRIGHTNESS, 128)
            val target = percent?.let { Math.round(it / 100f * 255) } ?: (cur + step * 25)
            val v = target.coerceIn(1, 255)
            val ok = if (Settings.System.canWrite(context)) {
                Settings.System.putInt(cr, Settings.System.SCREEN_BRIGHTNESS_MODE, Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL)
                Settings.System.putInt(cr, Settings.System.SCREEN_BRIGHTNESS, v)
            } else {
                RootShell.brightness(v)
            }
            if (ok) Math.round(v * 100f / 255) else null
        }
        else -> null
    }
}

class AndroidMedia(private val context: Context) : Media {
    override fun key(key: String): Boolean {
        val code = when (key) {
            "play" -> KeyEvent.KEYCODE_MEDIA_PLAY
            "pause" -> KeyEvent.KEYCODE_MEDIA_PAUSE
            "next" -> KeyEvent.KEYCODE_MEDIA_NEXT
            "previous" -> KeyEvent.KEYCODE_MEDIA_PREVIOUS
            else -> return false
        }
        val am = context.getSystemService(AudioManager::class.java) ?: return false
        val t = SystemClock.uptimeMillis()
        am.dispatchMediaKeyEvent(KeyEvent(t, t, KeyEvent.ACTION_DOWN, code, 0))
        am.dispatchMediaKeyEvent(KeyEvent(t, t, KeyEvent.ACTION_UP, code, 0))
        return true
    }

    /** Reads the active media session; needs Geeg's notification listener (enabled through root). */
    override fun nowPlaying(): String? = runCatching {
        val msm = context.getSystemService(android.media.session.MediaSessionManager::class.java) ?: return null
        val component = android.content.ComponentName(context, GeegNotificationListener::class.java)
        if (!GeegNotificationListener.connected) RootShell.allowListener()
        val meta = msm.getActiveSessions(component).firstOrNull { it.playbackState?.state == android.media.session.PlaybackState.STATE_PLAYING }
            ?.metadata ?: return null
        val title = meta.getString(android.media.MediaMetadata.METADATA_KEY_TITLE) ?: return null
        val artist = meta.getString(android.media.MediaMetadata.METADATA_KEY_ARTIST)
        if (artist.isNullOrBlank()) title else "$title — $artist"
    }.getOrNull()
}

class AndroidClipboard(private val context: Context) : Clipboard {
    private val cm get() = context.getSystemService(ClipboardManager::class.java)
    override fun read(): String? = cm?.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(context)?.toString()
    override fun write(text: String) {
        cm?.setPrimaryClip(ClipData.newPlainText("Geeg", text))
    }
}

class AndroidStatus(private val context: Context) : PhoneStatus {
    private val battery get() = context.getSystemService(BatteryManager::class.java)
    override fun batteryPercent(): Int? = battery?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)?.takeIf { it in 0..100 }
    override fun charging(): Boolean = battery?.isCharging == true
    override fun freeStorageBytes(): Long? = runCatching { StatFs(Environment.getDataDirectory().path).availableBytes }.getOrNull()
    override fun totalStorageBytes(): Long? = runCatching { StatFs(Environment.getDataDirectory().path).totalBytes }.getOrNull()
    override fun online(): Boolean {
        val cm = context.getSystemService(ConnectivityManager::class.java) ?: return false
        val caps = cm.getNetworkCapabilities(cm.activeNetwork) ?: return false
        return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
    }
}
