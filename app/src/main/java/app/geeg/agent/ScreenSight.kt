package app.geeg.agent

/**
 * Which apps' screens the cloud brain may read while it carries out a task in them (cfg, Dec 18:
 * a choice he can change, public apps to start with). What is on a screen leaves the phone when
 * the brain reads it, so messages, mail, passwords, wallet and banking are never shown to it,
 * whatever the choice.
 */
enum class ScreenSight(val title: String, val detail: String) {
    PUBLIC("Public apps only", "Browser, shopping, YouTube, music, maps and settings."),
    MOST("Everything but private apps", "Any app except messages, mail, passwords, wallet and banking."),
    NONE("No screen reading", "Geegee opens the page or app; you say each tap yourself."),
    ;

    /** True when the brain may read the screen of [packageName], an app of [kind] (an [AppKind] name, or null). */
    fun allows(packageName: String, kind: String? = null): Boolean = when (this) {
        NONE -> false
        MOST -> !isPrivate(packageName, kind)
        PUBLIC -> !isPrivate(packageName, kind) && isPublic(packageName, kind)
    }

    companion object {
        private val PRIVATE_KINDS = setOf("EMAIL", "MESSAGES", "CONTACTS", "PHONE", "CALENDAR", "PHOTOS", "FILES", "CAMERA")
        private val PUBLIC_KINDS = setOf("BROWSER", "MUSIC", "MAPS", "SETTINGS", "APP_STORE", "CALCULATOR", "CLOCK")

        /** Words in a package name that mark an app whose screen is cfg's own business. */
        private val PRIVATE_WORDS = Regex(
            """(?:^|[._])(?:mms|sms|messag\w*|messenger|whatsapp|telegram|signal|securesms|discord|slack|teams|instagram|facebook|snapchat|""" +
                """mail|gmail|gm|outlook|proton\w*|bank\w*|pay|paypal|venmo|cashapp|wallet\w*|walletnfcrel|revolut|wise|chase|""" +
                """bitwarden|x8bit|aegis|authenticator|keepass\w*|1password|lastpass|password\w*|vault|health|contacts|dialer|photos|gallery)(?:$|[._])""",
            RegexOption.IGNORE_CASE,
        )
        private val PUBLIC_WORDS = Regex(
            """(?:^|[._])(?:chrome|cromite|firefox|brave|browser|duckduckgo|opera|vivaldi|youtube|music|metrolist|auxio|spotify|maps|organicmaps|comaps|""" +
                """amazon|mshop|ebay|aliexpress|walmart|target|bestbuy|newegg|etsy|temu|shopping|settings|vending|fdroid|wikipedia|reddit)(?:$|[._])""",
            RegexOption.IGNORE_CASE,
        )

        fun isPrivate(packageName: String, kind: String?): Boolean = kind in PRIVATE_KINDS || PRIVATE_WORDS.containsMatchIn(packageName)

        fun isPublic(packageName: String, kind: String?): Boolean = kind in PUBLIC_KINDS || PUBLIC_WORDS.containsMatchIn(packageName)
    }
}
