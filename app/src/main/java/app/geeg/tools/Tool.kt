package app.geeg.tools

/**
 * One thing Geeg can do on the phone. The model only ever sees a tool's [name], [description] and
 * [params], and only for the tools in one [ToolGroup] at a time (a 4B model picks well from 5–8
 * tools, badly from 20). Code checks every argument before [run].
 */
interface Tool {
    val name: String
    val group: ToolGroup
    val description: String
    val params: List<Param>

    /** A: do it now. B: do it, say how to undo. C: read it back and wait for a clear yes. */
    fun tier(args: Map<String, String>): Tier = Tier.A

    /**
     * Called before a read-back: looks up who or what the call is about, so the question names the
     * real match and the yes runs on exactly that one. [Prepared.Ready.args] may add held values
     * under keys starting with "_" (the model can never set those: [ToolRegistry.check] drops them).
     */
    suspend fun prepare(args: Map<String, String>): Prepared = Prepared.Ready(args)

    suspend fun run(args: Map<String, String>): ToolResult
}

/** The result of [Tool.prepare]. */
sealed interface Prepared {
    /** Ask with [question] (null = the plain read-back) and, on a yes, run with [args]. */
    data class Ready(val args: Map<String, String>, val question: String? = null) : Prepared
    /** Nothing to ask: there is no match, or more than one. [spoken] says so. */
    data class Stop(val spoken: String) : Prepared
}

enum class Tier { A, B, C }

enum class ToolGroup(val keywords: Regex) {
    TIME_MATH(Regex("""\b(time|date|day|clock|timer|alarms?|wake|remind|minutes?|hours?|seconds?|calculate|plus|minus|times|divided|percent|convert|how many|what'?s \d|\d+\s*[-+*/x×÷^]\s*\d+)\b""", RegexOption.IGNORE_CASE)),
    PHONE(Regex("""\b(open|launch|close|wi-?fi|bluetooth|brightness|volume|flashlight|torch|do not disturb|dnd|airplane|battery|storage|clipboard|copy|paste|routine|goodnight|good night|good morning|brief(?:ing)?|dim|dimmer|brighter|darker)\b""", RegexOption.IGNORE_CASE)),
    MEDIA(Regex("""\b(play|pause|resume|skip|next|previous|song|music|track|spotify|queue|playlist)\b""", RegexOption.IGNORE_CASE)),
    INFO(Regex("""\b(weather|forecast|rain|search|look up|news|translate|where am i|directions|navigate|map|pok[eé]mon|pogo)\b""", RegexOption.IGNORE_CASE)),
    PEOPLE(Regex("""\b(call|text|message|msg|sms|calendar|meeting|event|appointment|notifications?|notifs?)\b""", RegexOption.IGNORE_CASE)),
    SCREEN(Regex("""\b(tap|press|click|scroll|swipe|type|go back|home screen|buttons?)\b""", RegexOption.IGNORE_CASE)),
    MEMORY_FILES(Regex("""\b(remember|note|notes|forget|say|said|told|file|files|photo|picture|pic|screen|script|termux)\b""", RegexOption.IGNORE_CASE)),
}

data class Param(
    val name: String,
    val type: Type,
    val description: String,
    val required: Boolean = true,
    val choices: List<String> = emptyList(),
) {
    enum class Type { TEXT, INT, NUMBER, CHOICE }

    /** The cleaned value, or null when it is not acceptable. */
    fun accept(raw: String?): String? {
        val v = raw?.trim().orEmpty()
        if (v.isEmpty()) return null
        if (v.length > MAX_TEXT || v.any { it.isISOControl() }) return null
        return when (type) {
            Type.TEXT -> v
            Type.INT -> v.toLongOrNull()?.toString()
            Type.NUMBER -> v.toDoubleOrNull()?.takeIf { it.isFinite() }?.let { v }
            Type.CHOICE -> choices.firstOrNull { it.equals(v, ignoreCase = true) }
        }
    }

    companion object {
        const val MAX_TEXT = 500
    }
}

/** What a tool did. [spoken] is one short sentence; [screen] may hold more. */
data class ToolResult(val ok: Boolean, val spoken: String, val screen: String = spoken) {
    companion object {
        fun done(spoken: String, screen: String = spoken) = ToolResult(true, spoken, screen)
        fun failed(spoken: String) = ToolResult(false, spoken)
    }
}

/** A validated call of [tool] with [args]. */
data class ToolCall(val tool: String, val args: Map<String, String> = emptyMap())
