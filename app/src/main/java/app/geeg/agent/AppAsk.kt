package app.geeg.agent

import app.geeg.tools.AppMatcher
import app.geeg.tools.InstalledApp

/** A kind of app named by what it is for ("my email", "the browser"); the phone knows which app that is. */
enum class AppKind(val words: Set<String>) {
    EMAIL(setOf("email", "emails", "e mail", "mail", "inbox")),
    BROWSER(setOf("browser", "web browser", "internet", "web")),
    MUSIC(setOf("music", "music player", "music app", "tunes")),
    MESSAGES(setOf("messages", "texts", "text messages", "sms", "messaging")),
    PHOTOS(setOf("photos", "pictures", "pics", "gallery", "photo gallery", "camera roll")),
    CAMERA(setOf("camera")),
    MAPS(setOf("maps", "map")),
    CALCULATOR(setOf("calculator")),
    CALENDAR(setOf("calendar")),
    CONTACTS(setOf("contacts", "address book")),
    FILES(setOf("files", "file manager", "downloads")),
    CLOCK(setOf("clock", "alarms")),
    PHONE(setOf("phone", "dialer", "phone app", "keypad")),
    SETTINGS(setOf("settings", "phone settings", "system settings")),
    APP_STORE(setOf("play store", "app store", "google play")),
    ;

    companion object {
        fun named(word: String): AppKind? = Said.norm(word).let { w -> entries.firstOrNull { w in it.words } }
    }
}

/** What cfg wants opened. */
sealed interface Wanted {
    /** [name] is what the open tool is given: the name the phone shows, or cfg's word when the app was found by its real name. */
    data class App(val app: InstalledApp, val name: String = app.label) : Wanted
    data class Kind(val kind: AppKind) : Wanted
}

/**
 * Hears an app being asked for in ordinary speech ("pull up YouTube", "let me see my photos",
 * "music"), not only in the fixed words "open X". Rules, no model, so it is instant in a call.
 * How sure the words are decides how loosely the name may match:
 * - after a word that can only mean "open" (open, launch, pull up, switch to…) a near miss counts
 *   ("open bit warden");
 * - after a word said about many things (show me, check, go to, use…) only an app's name (the one
 *   the phone shows, or its real one from its package) or the word for a kind of app counts
 *   ("show me the weather" opens nothing);
 * - with no such word at all, the same, and only for a few words ("YouTube", "music").
 */
object AppAsk {
    private enum class Trust { NAMED, CLOSE }

    private val QUESTION = Regex(
        """^(?:what|whats|why|how|hows|is|are|does|do|did|who|whos|when|where|wheres|which|should|would|will|was|were|can i|could i|tell me about|explain|describe)\b""",
    )
    private val WISH = Regex(
        """^(?:i (?:want|wanna|need|would like|d like|gotta|have to|got to)(?: to)?|id like(?: to)?|im (?:gonna|going to)|i m (?:gonna|going to)|lets|let s|let us|let me|lemme|time to) """,
    )
    private val STRONG = Regex(
        """^(?:open(?: up)?|launch|start up|pull up|bring up|fire up|boot up|pop open|switch(?: over)? to|jump (?:in)?to|hop (?:on|onto|into)|get (?:on|onto|into)|take me to|go (?:on|onto|into)) (.+)$""",
    )
    private val WEAK = Regex(
        """^(?:start|run|load(?: up)?|go to|head(?: over)? to|show me|see|check(?: on| out)?|use|get me(?: to| into)?|give me) (.+)$""",
    )
    private val TARGET_LEAD = Regex("""^(?:(?:the|my|that|this|our) )?(?:(?:app|application) )?(?:(?:called|named) )?""")
    private val TARGET_TAIL = Regex("""(?: (?:app|application))?(?: on (?:my|the|this) phone)?(?: up)?$""")

    fun find(said: String, apps: List<InstalledApp>): Wanted? {
        var text = Said.plain(said)
        if (text.isEmpty() || QUESTION.containsMatchIn(text)) return null
        val wished = WISH.find(text)?.also { text = text.substring(it.range.last + 1).trim() } != null
        STRONG.matchEntire(text)?.let { return target(it.groupValues[1], apps, Trust.CLOSE) }
        WEAK.matchEntire(text)?.let { return target(it.groupValues[1], apps, Trust.NAMED) }
        // No word for opening at all: only an app's own name or the word for a kind of app, and little else said.
        return if (wished || text.split(' ').size <= MAX_BARE_WORDS) target(text, apps, Trust.NAMED) else null
    }

    private fun target(raw: String, apps: List<InstalledApp>, trust: Trust): Wanted? {
        val name = raw.replace(TARGET_LEAD, "").replace(TARGET_TAIL, "").trim()
        if (name.isEmpty()) return null
        apps.firstOrNull { Said.norm(it.label) == name }?.let { return Wanted.App(it) }
        AppKind.named(name)?.let { return Wanted.Kind(it) }
        // The phone may show an app under a name of cfg's own ("yt"): its package still says "youtube".
        PackageNames.find(name, apps)?.let { return Wanted.App(it, name) }
        if (trust != Trust.CLOSE) return null
        val found = AppMatcher.find(name, apps)
        // Two different apps that both fit: the open tool asks which one.
        return found.takeIf { it.isNotEmpty() && it.map { a -> a.label.lowercase() }.distinct().size == 1 }?.first()?.let { Wanted.App(it) }
    }

    private const val MAX_BARE_WORDS = 3
}
