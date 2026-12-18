package app.geeg.agent

import app.geeg.tools.InstalledApp
import app.geeg.tools.Param
import app.geeg.tools.Tool
import app.geeg.tools.ToolGroup
import app.geeg.tools.ToolResult

/** What the agent's media tools need from Android, as an interface so the logic runs in JVM tests. */
interface MediaApps {
    /** The installed apps that can be asked to find and play something. */
    fun players(): List<InstalledApp>

    /** Asks [packageName] to find and play [query]; an empty query means "anything". False when it cannot be asked. */
    fun playFromSearch(packageName: String, query: String): Boolean

    fun open(packageName: String): Boolean

    /** Opens [uri], in [packageName] when given, else in whatever app the phone uses for it. */
    fun view(uri: String, packageName: String? = null): Boolean

    fun installed(packageName: String): Boolean
}

/** The music app cfg chose by name, kept between starts. */
interface MusicChoice {
    fun get(): String?
    fun set(packageName: String)
}

/** A web page's text, with the request's headers. Null when it could not be fetched. */
fun interface PageHttp {
    suspend fun get(url: String, headers: Map<String, String>): String?
}

class MusicPlay(private val media: MediaApps, private val choice: MusicChoice) : Tool {
    override val name = "music.play"
    override val group = ToolGroup.MEDIA
    override val description = "Plays a song, artist, album or just music in the music app on this phone."
    override val params = listOf(
        Param("query", Param.Type.TEXT, "what to play, like \"Hey Jude Beatles\"; leave out for just music", required = false),
        Param("player", Param.Type.TEXT, "the app to play it in, only if one was named", required = false),
    )

    override suspend fun run(args: Map<String, String>): ToolResult {
        val players = media.players()
        val named = args["player"]?.let { MusicPick.named(it, players) }
        val app = named ?: MusicPick.pick(players, choice.get()) ?: return ToolResult.failed("I can't find a music app on this phone.")
        val query = args["query"]?.trim().orEmpty()
        val where = if (app.label.trim().equals("music", ignoreCase = true)) "your music app" else app.label
        // An empty search is Android's way to say "play anything" (MEDIA_PLAY_FROM_SEARCH).
        if (media.playFromSearch(app.packageName, query)) {
            return ToolResult.done(if (query.isEmpty()) "Playing music in $where." else "Playing $query in $where.")
        }
        return if (media.open(app.packageName)) ToolResult.done("Opening $where.") else ToolResult.failed("${app.label} wouldn't open.")
    }
}

class MusicUse(private val media: MediaApps, private val choice: MusicChoice) : Tool {
    override val name = "music.use"
    override val group = ToolGroup.MEDIA
    override val description = "Sets which app plays music from now on."
    override val params = listOf(Param("player", Param.Type.TEXT, "the music app's name"))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val said = args.getValue("player")
        val app = MusicPick.named(said, media.players()) ?: return ToolResult.failed("I can't find a music app called $said on this phone.")
        choice.set(app.packageName)
        return ToolResult.done("Okay, music plays in ${app.label} from now on.")
    }
}

class YouTubePlay(private val http: PageHttp, private val media: MediaApps) : Tool {
    override val name = "youtube.play"
    override val group = ToolGroup.MEDIA
    override val description = "Finds the best YouTube video for a search and plays it."
    override val params = listOf(Param("query", Param.Type.TEXT, "what to look for on YouTube"))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val query = args.getValue("query").trim()
        val html = http.get(YouTubeResults.url(query), YouTubeResults.HEADERS) ?: return ToolResult.failed("I couldn't reach YouTube.")
        val inApp = media.installed(APP)
        val best = YouTubePick.best(query, YouTubeResults.parse(html))
        if (best == null) {
            // The page could not be read (YouTube changes it now and then): the search itself, to pick from by hand.
            return if (media.view(YouTubeResults.url(query), APP.takeIf { inApp })) {
                ToolResult.done("I couldn't pick one myself, so YouTube is open on the results for $query.")
            } else {
                ToolResult.failed("I couldn't open YouTube.")
            }
        }
        val opened = if (inApp) media.view("vnd.youtube:${best.id}", APP) else media.view(watchUrl(best.id), null)
        if (!opened) return ToolResult.failed("I found ${best.title}, but YouTube wouldn't open.")
        val by = if (best.channel.isBlank()) "" else ", by ${best.channel},"
        val seen = listOfNotNull(best.views?.let { "${"%,d".format(it)} views" }, best.age).joinToString(", ")
        return ToolResult.done("Playing ${best.title}$by on YouTube.", "${best.title}\n${best.channel}${if (seen.isEmpty()) "" else " · $seen"}\n${watchUrl(best.id)}")
    }

    companion object {
        const val APP = "com.google.android.youtube"

        fun watchUrl(id: String) = "https://www.youtube.com/watch?v=$id"
    }
}

class LinkOpen(private val media: MediaApps) : Tool {
    override val name = "link.open"
    override val group = ToolGroup.INFO
    override val description = "Opens a web address in the browser."
    override val params = listOf(Param("url", Param.Type.TEXT, "the full address, starting with https://"))

    override suspend fun run(args: Map<String, String>): ToolResult {
        val url = args.getValue("url").trim()
        // Web pages only: never a file, an app's private address or a script.
        if (!WEB.matches(url)) return ToolResult.failed("That isn't a web address I can open.")
        return if (media.view(url, null)) ToolResult.done("Opening it.", "Opened $url") else ToolResult.failed("The browser wouldn't open it.")
    }

    private companion object {
        val WEB = Regex("""https?://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:[:/?#]\S*)?""")
    }
}
