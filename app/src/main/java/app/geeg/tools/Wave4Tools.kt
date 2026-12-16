package app.geeg.tools

/**
 * Wave 4: using the screen like a person would, in PokeClaw's pattern (accessibility: read the
 * screen, tap, type, scroll), but built for a 4B model and Geeg's confirm tiers:
 * - Geeg taps by the button's **words**, never by x/y, and code (not the model) finds the button.
 * - One step per request. Multi-step phone tasks stay fixed shortcuts (AndroidWorld 58.6 is not
 *   reliable enough to let a 4B act alone).
 * - A tap on anything that sends, pays, deletes, calls, installs or posts is tier C: read back,
 *   wait for a clear yes. Typing is tier B; scrolling, back and home are tier A.
 * Remove: delete this file, the screen rules in ToolRules, its line in PhoneTools and the actions
 * in GeegAccessibility.
 */
interface ScreenControl {
    /** The words on each tappable thing on the screen, or null when screen control isn't on. */
    fun buttons(): List<String>?

    /** Taps the thing labelled exactly [label] (as returned by [buttons]). */
    fun tap(label: String): Boolean

    /** Types [text] into [field] (by its label or hint), or into the focused or first text box. */
    fun type(text: String, field: String?): Boolean

    fun scroll(down: Boolean): Boolean

    fun back(): Boolean

    fun home(): Boolean
}

/** Finds the button cfg meant, from his words, among the screen's labels. Pure, so it is tested. */
object ScreenMatch {
    /** The best label for [wanted]: exact, then whole-word, then most shared words. Null if nothing is close. */
    fun best(labels: List<String>, wanted: String): String? {
        val w = norm(wanted)
        if (w.isEmpty()) return null
        labels.firstOrNull { norm(it) == w }?.let { return it }
        labels.filter { Regex("""\b${Regex.escape(w)}\b""").containsMatchIn(norm(it)) }
            .minByOrNull { it.length }?.let { return it }
        val wantWords = w.split(' ').toSet()
        return labels
            .map { it to norm(it).split(' ').toSet().intersect(wantWords).size }
            .filter { (_, shared) -> shared * 2 >= wantWords.size && shared > 0 }
            .maxWithOrNull(compareBy<Pair<String, Int>> { it.second }.thenBy { -it.first.length })
            ?.first
    }

    /** Taps that act on the world (send, pay, delete…) always need a clear yes. */
    fun risky(label: String): Boolean = RISKY.containsMatchIn(label)

    private val RISKY = Regex(
        """\b(send|post|publish|share|reply|buy|pay|purchase|order|checkout|subscribe|donate|transfer|delete|remove|erase|clear|uninstall|install|update|confirm|accept|agree|allow|call|dial|sign out|log ?out|reset|submit|book|unfollow|block|report)\b""",
        RegexOption.IGNORE_CASE,
    )

    private fun norm(s: String) = s.lowercase().replace(Regex("""[^a-z0-9 ]"""), " ").replace(Regex("""\s+"""), " ").trim()
}

object Wave4 {
    fun tools(screen: ScreenControl): List<Tool> =
        listOf(ScreenButtons(screen), ScreenTap(screen), ScreenType(screen), ScreenScroll(screen), ScreenBack(screen), ScreenHome(screen))

    internal const val OFF = "Screen control isn't on. It turns on through root the first time; try again in a moment."
}

class ScreenButtons(private val screen: ScreenControl) : Tool {
    override val name = "screen.buttons"
    override val group = ToolGroup.SCREEN
    override val description = "Says what can be tapped on the screen."
    override val params = emptyList<Param>()
    override suspend fun run(args: Map<String, String>): ToolResult {
        val labels = screen.buttons() ?: return ToolResult.failed(Wave4.OFF)
        if (labels.isEmpty()) return ToolResult.failed("I can't see anything to tap.")
        val few = labels.take(8).joinToString(", ")
        return ToolResult.done("You can tap: $few${if (labels.size > 8) ", and more" else ""}.", labels.joinToString("\n"))
    }
}

class ScreenTap(private val screen: ScreenControl) : Tool {
    override val name = "screen.tap"
    override val group = ToolGroup.SCREEN
    override val description = "Taps a button or item on the screen by its words."
    override val params = listOf(Param("label", Param.Type.TEXT, "the words on the button"))

    override fun tier(args: Map<String, String>): Tier {
        val label = args["label"].orEmpty()
        val target = screen.buttons()?.let { ScreenMatch.best(it, label) } ?: label
        return if (ScreenMatch.risky(label) || ScreenMatch.risky(target)) Tier.C else Tier.B
    }

    override suspend fun run(args: Map<String, String>): ToolResult {
        val labels = screen.buttons() ?: return ToolResult.failed(Wave4.OFF)
        val wanted = args.getValue("label")
        val target = ScreenMatch.best(labels, wanted) ?: return ToolResult.failed("I can't see \"$wanted\" on the screen.")
        return if (screen.tap(target)) ToolResult.done("Tapped $target. Say \"go back\" to undo.") else ToolResult.failed("Tapping $target didn't work.")
    }
}

class ScreenType(private val screen: ScreenControl) : Tool {
    override val name = "screen.type"
    override val group = ToolGroup.SCREEN
    override val description = "Types text into a text box on the screen."
    override val params = listOf(
        Param("text", Param.Type.TEXT, "what to type"),
        Param("field", Param.Type.TEXT, "the text box's name", required = false),
    )
    override fun tier(args: Map<String, String>) = Tier.B
    override suspend fun run(args: Map<String, String>): ToolResult {
        if (screen.buttons() == null) return ToolResult.failed(Wave4.OFF)
        return if (screen.type(args.getValue("text"), args["field"])) ToolResult.done("Typed it. Nothing is sent until you say so.")
        else ToolResult.failed("I can't find a text box to type in.")
    }
}

class ScreenScroll(private val screen: ScreenControl) : Tool {
    override val name = "screen.scroll"
    override val group = ToolGroup.SCREEN
    override val description = "Scrolls the screen up or down."
    override val params = listOf(Param("direction", Param.Type.CHOICE, "which way", required = false, choices = listOf("down", "up")))
    override suspend fun run(args: Map<String, String>): ToolResult {
        if (screen.buttons() == null) return ToolResult.failed(Wave4.OFF)
        val down = args["direction"] != "up"
        return if (screen.scroll(down)) ToolResult.done("Scrolled ${if (down) "down" else "up"}.") else ToolResult.failed("There's nothing to scroll.")
    }
}

class ScreenBack(private val screen: ScreenControl) : Tool {
    override val name = "screen.back"
    override val group = ToolGroup.SCREEN
    override val description = "Goes back, like the back button."
    override val params = emptyList<Param>()
    override suspend fun run(args: Map<String, String>): ToolResult =
        if (screen.back()) ToolResult.done("Went back.") else ToolResult.failed(Wave4.OFF)
}

class ScreenHome(private val screen: ScreenControl) : Tool {
    override val name = "screen.home"
    override val group = ToolGroup.SCREEN
    override val description = "Goes to the home screen."
    override val params = emptyList<Param>()
    override suspend fun run(args: Map<String, String>): ToolResult =
        if (screen.home()) ToolResult.done("Home screen.") else ToolResult.failed(Wave4.OFF)
}
