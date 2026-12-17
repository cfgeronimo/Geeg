package app.geeg.tools

class FakeAlarms : Alarms {
    val timers = ArrayList<Pair<Long, String?>>()
    val alarms = ArrayList<Triple<Int, Int, String?>>()
    var shown = 0
    override fun setTimer(seconds: Long, label: String?) { timers += seconds to label }
    override fun setAlarm(hour: Int, minute: Int, label: String?) { alarms += Triple(hour, minute, label) }
    override fun showAlarms() { shown++ }
}

class FakeApps(val list: List<InstalledApp>, var root: Boolean = true) : Apps {
    val launched = ArrayList<String>()
    val stopped = ArrayList<String>()
    override fun installed() = list
    override fun launch(packageName: String): Boolean { launched += packageName; return true }
    override fun forceStop(packageName: String): Boolean { if (root) stopped += packageName; return root }
}

class FakeDevice : Device {
    val toggles = ArrayList<Pair<String, Boolean>>()
    val levels = mutableMapOf("volume" to 50, "brightness" to 50)
    override fun toggle(setting: String, on: Boolean): Boolean { toggles += setting to on; return true }
    override fun level(setting: String, percent: Int?, step: Int): Int {
        val v = percent ?: (levels.getValue(setting) + step * 10).coerceIn(0, 100)
        levels[setting] = v
        return v
    }
}

class FakeMedia(var playing: String? = "Snooze — SZA") : Media {
    val keys = ArrayList<String>()
    override fun key(key: String): Boolean { keys += key; return true }
    override fun nowPlaying() = playing
}

class FakeClipboard(var text: String? = null) : Clipboard {
    override fun read() = text
    override fun write(text: String) { this.text = text }
}

class FakeStatus : PhoneStatus {
    override fun batteryPercent() = 64
    override fun charging() = true
    override fun freeStorageBytes() = 41_000_000_000L
    override fun totalStorageBytes() = 128_000_000_000L
    override fun online() = true
}
