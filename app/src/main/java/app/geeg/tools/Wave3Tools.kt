package app.geeg.tools

import java.net.URLEncoder

/** What wave 3 needs from Android. */
data class FileHit(val name: String, val folder: String, val uri: String, val sizeBytes: Long, val modifiedMillis: Long)

interface Files {
    /** Files in the shared folders (Download, Documents, Pictures, DCIM, Music, Movies) whose name contains [query]. */
    fun find(query: String, limit: Int = 5): List<FileHit>
    fun open(uri: String): Boolean
    /** The newest photo or screenshot, as a content uri. */
    fun latestImage(screenshotsOnly: Boolean): String?
}

interface TextReader {
    /** On-device text recognition of an image; null when it fails. */
    suspend fun read(imageUri: String): String?
}

interface ScreenText {
    /** The text on the screen right now (accessibility service), or null when it isn't enabled. */
    fun current(): String?
}

interface Maps {
    fun open(uri: String): Boolean
    /** "Street, City" for a point, or null offline. */
    fun address(lat: Double, lon: Double): String?
}

interface Termux {
    fun installed(): Boolean
    /** Runs a saved script ~/geeg/<name>.sh in Termux. */
    fun run(name: String): Boolean
}

fun interface Translator {
    suspend fun translate(text: String, language: String): String?
}

/** Wave 3 (heavier, or less certain on a 4B): files, photo text, screen reading, maps, Termux, translate. */
object Wave3 {
    fun tools(files: Files, ocr: TextReader, screen: ScreenText, maps: Maps, location: Location, termux: Termux, translator: Translator): List<Tool> =
        listOf(FileFind(files), FileOpen(files), PhotoText(files, ocr), ScreenRead(screen), MapsDirections(maps), WhereAmI(location, maps), TermuxRun(termux), Translate(translator))
}

class FileFind(private val files: Files) : Tool {
    override val name = "file.find"
    override val group = ToolGroup.MEMORY_FILES
    override val description = "Finds files on the phone by name."
    override val params = listOf(Param("name", Param.Type.TEXT, "part of the file name"))
    override suspend fun run(args: Map<String, String>): ToolResult {
        val hits = files.find(args.getValue("name"))
        if (hits.isEmpty()) return ToolResult.done("I didn't find a file called ${args["name"]}.")
        val spoken = if (hits.size == 1) "Found ${hits[0].name} in ${hits[0].folder}." else "Found ${hits.size} files. The newest is ${hits[0].name} in ${hits[0].folder}."
        return ToolResult.done(spoken, hits.joinToString("\n") { "${it.name} — ${it.folder}, ${it.sizeBytes / 1024} KB" })
    }
}

class FileOpen(private val files: Files) : Tool {
    override val name = "file.open"
    override val group = ToolGroup.MEMORY_FILES
    override val description = "Opens a file on the phone by name."
    override val params = listOf(Param("name", Param.Type.TEXT, "part of the file name"))
    override suspend fun run(args: Map<String, String>): ToolResult {
        val hit = files.find(args.getValue("name"), 1).firstOrNull() ?: return ToolResult.failed("I didn't find ${args["name"]}.")
        return if (files.open(hit.uri)) ToolResult.done("Opening ${hit.name}.") else ToolResult.failed("No app can open ${hit.name}.")
    }
}

class PhotoText(private val files: Files, private val ocr: TextReader) : Tool {
    override val name = "photo.read_text"
    override val group = ToolGroup.MEMORY_FILES
    override val description = "Reads the text in the newest photo or screenshot."
    override val params = listOf(Param("which", Param.Type.CHOICE, "photo or screenshot", required = false, choices = listOf("photo", "screenshot")))
    override suspend fun run(args: Map<String, String>): ToolResult {
        val uri = files.latestImage(args["which"] == "screenshot") ?: return ToolResult.failed("I can't find a recent picture.")
        val text = ocr.read(uri)?.trim()?.takeIf { it.isNotEmpty() } ?: return ToolResult.done("I don't see any text in it.")
        val spoken = text.replace(Regex("""\s+"""), " ").let { if (it.length > 240) it.take(240).substringBeforeLast(' ') + "…" else it }
        return ToolResult.done("It says: $spoken", text)
    }
}

class ScreenRead(private val screen: ScreenText) : Tool {
    override val name = "screen.read"
    override val group = ToolGroup.MEMORY_FILES
    override val description = "Reads the text on the screen."
    override val params = emptyList<Param>()
    override suspend fun run(args: Map<String, String>): ToolResult {
        val text = screen.current()?.trim()?.takeIf { it.isNotEmpty() } ?: return ToolResult.failed("Screen reading isn't on. It turns on through root the first time; try again in a moment.")
        val spoken = text.replace(Regex("""\s+"""), " ").let { if (it.length > 240) it.take(240).substringBeforeLast(' ') + "…" else it }
        return ToolResult.done(spoken, text)
    }
}

class MapsDirections(private val maps: Maps) : Tool {
    override val name = "maps.directions"
    override val group = ToolGroup.INFO
    override val description = "Starts directions to a place in Google Maps."
    override val params = listOf(
        Param("to", Param.Type.TEXT, "where to"),
        Param("mode", Param.Type.CHOICE, "how", required = false, choices = listOf("drive", "walk", "bike", "transit")),
    )
    override suspend fun run(args: Map<String, String>): ToolResult {
        val to = args.getValue("to")
        return if (maps.open(uri(to, args["mode"]))) ToolResult.done("Directions to $to.") else ToolResult.failed("Google Maps isn't installed.")
    }

    companion object {
        fun uri(to: String, mode: String?): String {
            val m = when (mode) { "walk" -> "w"; "bike" -> "b"; "transit" -> "r"; else -> "d" }
            return if (mode == "transit") "https://www.google.com/maps/dir/?api=1&travelmode=transit&destination=" + URLEncoder.encode(to, "UTF-8")
            else "google.navigation:q=" + URLEncoder.encode(to, "UTF-8") + "&mode=" + m
        }
    }
}

class WhereAmI(private val location: Location, private val maps: Maps) : Tool {
    override val name = "maps.where_am_i"
    override val group = ToolGroup.INFO
    override val description = "Says where the phone is."
    override val params = emptyList<Param>()
    override suspend fun run(args: Map<String, String>): ToolResult {
        val p = location.lastKnown() ?: return ToolResult.failed("I can't get your location.")
        val addr = maps.address(p.lat, p.lon)
        return ToolResult.done(addr?.let { "You're near $it." } ?: "You're at %.4f, %.4f.".format(java.util.Locale.ROOT, p.lat, p.lon))
    }
}

class TermuxRun(private val termux: Termux) : Tool {
    override val name = "termux.run"
    override val group = ToolGroup.MEMORY_FILES
    override val description = "Runs one of cfg's saved Termux scripts by name."
    override val params = listOf(Param("script", Param.Type.TEXT, "the script's name"))

    /** Only saved scripts with a plain name run; nothing written by the model runs unseen. */
    override suspend fun run(args: Map<String, String>): ToolResult {
        val name = scriptName(args.getValue("script")) ?: return ToolResult.failed("Script names are letters, numbers and dashes.")
        if (!termux.installed()) return ToolResult.failed("Termux isn't installed. Installing it needs cfg's yes.")
        return if (termux.run(name)) ToolResult.done("Running $name in Termux.") else ToolResult.failed("Termux didn't accept it. Geeg needs Termux's run-command permission.")
    }

    companion object {
        private val ok = Regex("""^[a-z0-9][a-z0-9_-]{0,40}$""")
        fun scriptName(spoken: String): String? = spoken.trim().lowercase().removeSuffix(".sh").removeSuffix(" script").replace(' ', '-').takeIf(ok::matches)
    }
}

class Translate(private val translator: Translator) : Tool {
    override val name = "translate"
    override val group = ToolGroup.INFO
    override val description = "Translates a phrase into another language, offline."
    override val params = listOf(Param("text", Param.Type.TEXT, "the phrase"), Param("language", Param.Type.TEXT, "the language, like Spanish"))
    override suspend fun run(args: Map<String, String>): ToolResult {
        val out = translator.translate(args.getValue("text"), args.getValue("language"))?.trim()?.trim('"')?.takeIf { it.isNotEmpty() }
            ?: return ToolResult.failed("I couldn't translate that.")
        return ToolResult.done(out)
    }
}
