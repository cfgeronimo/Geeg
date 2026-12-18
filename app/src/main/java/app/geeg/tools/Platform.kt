package app.geeg.tools

/**
 * What the wave 1 tools need from Android, as small interfaces so the logic runs in JVM tests.
 * The real versions are in AndroidPlatform.kt.
 */
interface Alarms {
    fun setTimer(seconds: Long, label: String?)
    fun setAlarm(hour: Int, minute: Int, label: String?)
    fun showAlarms()
}

/** Alarms that do nothing: the test-farm build, so tools-on cases never leave anything to ring. */
object NoAlarms : Alarms {
    override fun setTimer(seconds: Long, label: String?) = Unit
    override fun setAlarm(hour: Int, minute: Int, label: String?) = Unit
    override fun showAlarms() = Unit
}

data class InstalledApp(val label: String, val packageName: String)

/** An app found by a name other than the one the phone shows; [say] is the name to say back. */
data class NamedApp(val app: InstalledApp, val say: String)

interface Apps {
    fun installed(): List<InstalledApp>
    fun launch(packageName: String): Boolean
    /** Force-stops an app (root). False when root isn't available. */
    fun forceStop(packageName: String): Boolean

    /** The phone's app for a kind of thing ("EMAIL", "BROWSER", "MUSIC"…, see app.geeg.agent.AppKind), or null. */
    fun defaultFor(kind: String): InstalledApp? = null
}

interface Device {
    /** Returns false when Android (and root) won't allow it. */
    fun toggle(setting: String, on: Boolean): Boolean
    /** [percent] 0–100, or null with [step] +1/-1 for up/down. Returns the new level, or null. */
    fun level(setting: String, percent: Int?, step: Int): Int?
}

interface Media {
    fun key(key: String): Boolean
    /** "Title — Artist", or null when nothing is playing (needs the notification listener). */
    fun nowPlaying(): String?
}

interface Clipboard {
    fun read(): String?
    fun write(text: String)
}

interface PhoneStatus {
    fun batteryPercent(): Int?
    fun charging(): Boolean
    fun freeStorageBytes(): Long?
    fun totalStorageBytes(): Long?
    fun online(): Boolean
}
