package app.geeg.tools

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/** All tools, the prompt and grammar for one group, and the checks on a model's call. */
class ToolRegistry(
    tools: List<Tool>,
    /** Names of tools that are switched off right now: never shown to the model, never run. */
    private val off: () -> Set<String> = { emptySet() },
) {

    val all: Map<String, Tool> = tools.associateBy { it.name }

    init {
        require(all.size == tools.size) { "Two tools share a name" }
    }

    operator fun get(name: String): Tool? = all[name]?.takeIf { name !in off() }

    fun inGroup(group: ToolGroup): List<Tool> = off().let { hidden -> all.values.filter { it.group == group && it.name !in hidden } }

    /** The tool list shown to the model for one group. */
    fun promptFor(group: ToolGroup): String = buildString {
        appendLine("Tools you can call. Reply with one JSON object and nothing else:")
        appendLine("""{"tool": "<name>", "args": {"<param>": "<value>"}}""")
        appendLine("""If no tool fits, reply {"tool": "none"}.""")
        for (t in inGroup(group)) {
            append("- ").append(t.name).append(": ").append(t.description)
            if (t.params.isNotEmpty()) {
                append(" Args: ")
                append(
                    t.params.joinToString("; ") { p ->
                        val opt = if (p.required) "" else " (optional)"
                        val ch = if (p.choices.isNotEmpty()) " one of ${p.choices.joinToString("|")}" else ""
                        "${p.name} = ${p.description}$ch$opt"
                    },
                )
            }
            appendLine()
        }
    }

    /**
     * A llama.cpp GBNF grammar that only allows a call to one of this group's tools, so a small
     * model cannot write anything else. Argument values are strings; [check] validates them.
     */
    fun grammarFor(group: ToolGroup): String {
        val names = (inGroup(group).map { it.name } + "none").joinToString(" | ") { "\"\\\"$it\\\"\"" }
        return """
            root ::= "{" ws "\"tool\"" ws ":" ws name ( ws "," ws "\"args\"" ws ":" ws args )? ws "}"
            name ::= $names
            args ::= "{" ws ( pair ( ws "," ws pair )* )? ws "}"
            pair ::= str ws ":" ws str
            str ::= "\"" ( [^"\\\x00-\x1f] | "\\" ["\\/bfnrt] )* "\""
            ws ::= [ \t\n]*
        """.trimIndent()
    }

    /** Parses and checks a model's JSON reply. Null when it is not a valid call (or is "none"). */
    fun parse(reply: String): ToolCall? {
        val start = reply.indexOf('{')
        val end = reply.lastIndexOf('}')
        if (start < 0 || end <= start) return null
        val obj = runCatching { Json.parseToJsonElement(reply.substring(start, end + 1)).jsonObject }.getOrNull()
            ?: return null
        val name = (obj["tool"] as? JsonPrimitive)?.content ?: return null
        val rawArgs = (obj["args"] as? JsonObject)?.mapValues { (_, v) ->
            (v as? JsonPrimitive)?.content ?: v.toString()
        }.orEmpty()
        return check(ToolCall(name, rawArgs))
    }

    /** Keeps only known params with acceptable values; null if the tool is unknown or a required one is missing. */
    fun check(call: ToolCall): ToolCall? {
        val tool = get(call.tool) ?: return null
        val clean = LinkedHashMap<String, String>()
        for (p in tool.params) {
            val v = p.accept(call.args[p.name])
            if (v == null) {
                if (p.required) return null
            } else {
                clean[p.name] = v
            }
        }
        return ToolCall(tool.name, clean)
    }
}
