package app.geeg.diagnostics

import app.geeg.laptop.LinkState
import app.geeg.mind.MemoryItem
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/** The phone model's last answer, recorded by the on-phone client: how long and how fast. */
object PhoneSpeed {
    data class Last(val model: String, val seconds: Double, val tokens: Int)

    @Volatile var last: Last? = null
        private set

    fun record(model: String, millis: Long, tokens: Int) {
        last = Last(model, millis / 1000.0, tokens)
    }
}

/**
 * What the Diagnostics tab shows (finish plan step 1b): the model and its speed, the laptop link,
 * memory counts, the last backup, storage and RAM, and how the last tool runs went. Read-only, and
 * no message text or tool arguments appear in it.
 */
class Diagnostics(
    private val model: () -> String,
    private val speed: () -> PhoneSpeed.Last? = { PhoneSpeed.last },
    private val handoffOn: () -> Boolean,
    private val link: () -> LinkState,
    private val linkedTo: () -> String?,
    private val memory: () -> List<MemoryItem>,
    /** Epoch milliseconds of the last backup the laptop took, or null when none is recorded. */
    private val lastBackup: () -> Long?,
    private val storageBytes: () -> Long,
    private val appRamBytes: () -> Long,
    private val freeRamBytes: () -> Long,
    private val toolLog: () -> List<String>,
    private val now: () -> Long = System::currentTimeMillis,
    private val zone: ZoneId = ZoneId.systemDefault(),
) {
    fun rows(): List<Pair<String, String>> {
        val items = runCatching(memory).getOrDefault(emptyList())
        val byCategory = items.groupingBy { it.category }.eachCount()
            .entries.sortedByDescending { it.value }
            .joinToString(", ") { "${it.key.name.lowercase()} ${it.value}" }
        val s = speed()
        val tools = runCatching(toolLog).getOrDefault(emptyList()).takeLast(TOOL_RUNS).mapNotNull(::parse)
        return listOf(
            "Phone model" to model(),
            "Last phone answer" to (
                s?.let { String.format(Locale.US, "%.1f s, %d tokens (%.1f tokens/s overall)", it.seconds, it.tokens, if (it.seconds > 0) it.tokens / it.seconds else 0.0) }
                    ?: "none since Geeg started"
                ),
            "Laptop hand-off" to when {
                !handoffOn() -> "off"
                linkedTo() == null -> "on, but not linked"
                else -> when (link()) {
                    LinkState.WIFI -> "connected over Wi-Fi (${linkedTo()})"
                    LinkState.USB -> "connected over USB"
                    LinkState.RECONNECTING -> "reconnecting; the phone answers meanwhile"
                    LinkState.OFF -> "starting"
                }
            },
            "Memory" to if (items.isEmpty()) "empty" else "${items.size} items: $byCategory",
            "Last backup" to (lastBackup()?.let { "${stamp(it)} (${ago(now() - it)} ago)" } ?: "none recorded"),
            "Geeg's storage" to size(storageBytes()),
            "RAM" to "Geeg uses ${size(appRamBytes())}; ${size(freeRamBytes())} free on the phone",
            "Last ${tools.size} tool runs" to when {
                tools.isEmpty() -> "none yet"
                else -> {
                    val failed = tools.count { !it.ok }
                    val slow = tools.count { it.millis > SLOW_MILLIS }
                    val median = tools.map { it.millis }.sorted()[tools.size / 2]
                    "$failed failed, $slow slower than ${SLOW_MILLIS / 1000} s, median ${String.format(Locale.US, "%.1f", median / 1000.0)} s"
                }
            },
        ) + tools.asReversed().map { "${stamp(it.at)}  ${it.tool}" to "${if (it.ok) "ok" else "failed"}, ${String.format(Locale.US, "%.1f", it.millis / 1000.0)} s" }
    }

    private data class Run(val at: Long, val tool: String, val ok: Boolean, val millis: Long)

    /** A ToolLog line: time, tool, ok or failed, milliseconds. */
    private fun parse(line: String): Run? {
        val p = line.split('\t')
        if (p.size < 4) return null
        return Run(p[0].toLongOrNull() ?: return null, p[1], p[2] == "ok", p[3].toLongOrNull() ?: return null)
    }

    private fun stamp(at: Long) = STAMP.format(Instant.ofEpochMilli(at).atZone(zone))

    private fun ago(millis: Long): String {
        val minutes = millis.coerceAtLeast(0) / 60_000
        return when {
            minutes < 60 -> "$minutes min"
            minutes < 48 * 60 -> "${minutes / 60} h"
            else -> "${minutes / (24 * 60)} days"
        }
    }

    companion object {
        const val TOOL_RUNS = 20
        const val SLOW_MILLIS = 8_000L
        private val STAMP = DateTimeFormatter.ofPattern("MMM d, h:mm a", Locale.US)

        fun size(bytes: Long): String = when {
            bytes >= 1L shl 30 -> String.format(Locale.US, "%.1f GB", bytes / (1L shl 30).toDouble())
            bytes >= 1L shl 20 -> "${bytes shr 20} MB"
            else -> "${bytes shr 10} KB"
        }
    }
}
