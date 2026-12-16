package app.geeg.tools

import java.io.File

/**
 * Every tool Geeg runs, one line each: time, tool, ok or failed, milliseconds. Arguments are left
 * out (they can hold names or message text). Kept on the phone, newest [KEEP] lines only.
 */
class ToolLog(private val file: File, private val now: () -> Long = System::currentTimeMillis) {

    @Synchronized
    fun add(call: ToolCall, result: ToolResult, millis: Long) {
        file.parentFile?.mkdirs()
        file.appendText("${now()}\t${call.tool}\t${if (result.ok) "ok" else "failed"}\t$millis\n")
        val lines = file.readLines()
        if (lines.size > KEEP + KEEP / 5) file.writeText(lines.takeLast(KEEP).joinToString("\n", postfix = "\n"))
    }

    @Synchronized
    fun recent(limit: Int = 20): List<String> = if (file.exists()) file.readLines().takeLast(limit) else emptyList()

    private companion object {
        const val KEEP = 500
    }
}
