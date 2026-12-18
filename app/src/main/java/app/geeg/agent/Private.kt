package app.geeg.agent

import app.geeg.mind.Secrets

/**
 * The phone's one screen for house rule 3: nothing personal goes to a cloud model, free or paid. The same
 * idea as the laptop's (laptop/swarm/screen.py): a secret, an email address, a phone number, a
 * street address, someone cfg knows by name, or his own life. Everything a model service would be
 * sent passes through here first ([CloudBrain]); what does not pass stays with the phone's model.
 */
class Private(
    /** People cfg knows: his contacts and the people in Geegee's memory. Read when asked, so new ones count. */
    private val names: () -> Set<String> = { emptySet() },
) {
    fun personal(text: String): Boolean = why(text) != null

    /** What makes [text] personal, in a few words, or null when it may leave the phone. */
    fun why(text: String): String? = when {
        Secrets.looksSecret(text) -> "a secret"
        EMAIL.containsMatchIn(text) -> "an email address"
        PHONE.containsMatchIn(text) -> "a phone number"
        ADDRESS.containsMatchIn(text) -> "a street address"
        OWN_LIFE.containsMatchIn(text) -> "something about your own life"
        namesSomeone(text) -> "someone you know"
        else -> null
    }

    private fun namesSomeone(text: String): Boolean {
        // "Dana's birthday" names Dana.
        val words = Said.norm(text.replace(Regex("""['’]s\b"""), ""))
        return names().any { name ->
            val whole = Said.norm(name)
            if (whole.length < MIN_NAME || whole in SELF) return@any false
            val first = whole.substringBefore(' ')
            when {
                // A name of several words, as it stands in the phone book ("Best Buy", "Dana Smith").
                first != whole && has(words, whole) -> true
                // One word, or the first name alone: only when it is not also an everyday word. A phone book
                // holds "Home", "Work" and shops; their words are in half of what is said.
                first.length >= MIN_NAME && first !in EVERYDAY && first !in COMMON -> has(words, first)
                else -> false
            }
        }
    }

    private fun has(words: String, name: String) = Regex("""(?:^| )${Regex.escape(name)}(?: |$)""").containsMatchIn(words)

    private companion object {
        const val MIN_NAME = 3
        val EMAIL = Regex("""[\w.+-]+@[\w-]+\.[\w.-]+""")
        val PHONE = Regex("""(?<![\d.])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?!\d)""")
        val ADDRESS = Regex(
            """\b\d{1,5} (?:[a-z]+ ){1,3}(?:street|st|avenue|ave|road|rd|boulevard|blvd|lane|ln|terrace)\b""",
            RegexOption.IGNORE_CASE,
        )
        val OWN_LIFE = Regex(
            """\bmy (?:wife|husband|girlfriend|boyfriend|partner|fianc[eé]e?|ex|mom|mum|mother|dad|father|son|daughter|kid|kids|child|children|""" +
                """brother|sister|family|boss|manager|coworker|landlord|doctor|therapist|dentist|lawyer|accountant|bank(?: account)?|salary|paycheck|""" +
                """rent|mortgage|debt|taxes|credit score|diagnosis|prescription|medication|meds|health|(?:home )?address|birthday)\b""" +
                """|\bi(?: am|'m| have been|'ve been)? feel(?:ing)?\b|\bi felt\b|\bwhere i live\b""",
            RegexOption.IGNORE_CASE,
        )
        /** cfg and Geegee themselves are not "someone cfg knows". */
        val SELF = setOf("cfg", "geeg", "geegee", "me", "myself")

        /** Everyday words: as a contact's only or first word they name a place or a shop, not a person in a sentence. */
        val COMMON: Set<String> = (
            "the be to of and a in that have i it for not on with he as you do at this but his by from they we say her she or an " +
            "will my one all would there their what so up out if about who get which go me when make can like time no just him know " +
            "take people into year your good some could them see other than then now look only come its over think also back after " +
            "use two how our work first well way even new want because any these give day most us is are was were been has had did " +
            "does am being here where why very much many more less best better great big small little long short high low old young " +
            "early late next last same different right left top bottom home house office school shop store market mall bank doctor " +
            "dentist clinic hospital pharmacy vet salon gym hotel bar cafe coffee restaurant pizza taxi cab airport airline garage " +
            "repair service services support customer care help info sales team club group main mobile cell phone fax landline " +
            "number voicemail emergency police fire insurance landlord plumber electric electrician water gas internet cable " +
            "delivery order orders rental rent car cars auto bike bus train travel budget cheap free deal deals buy sell pay food " +
            "kitchen garden pool park church city town county state national central north south east west street road center " +
            "centre company corp inc ltd llc co studio media news tv radio music video game games play sports golf tennis fitness " +
            "yoga pet pets dog cat baby kids child family friend friends neighbor boss manager admin assistant reception front desk " +
            "security maintenance cleaning red blue green black white gold silver sun moon star sky sea river lake hill wood stone " +
            "rock sand ice snow rain wind three four five six seven eight nine ten hundred monday tuesday wednesday thursday friday " +
            "saturday sunday january february march april june july august september october november december morning night today " +
            "tomorrow tonight weekend open close start stop call text mail email message chat talk tell ask find search check show " +
            "send read write run set add watch listen book plan test try move turn put pick drop fix build learn teach need feel " +
            "keep let begin seem leave meet hold bring happen thing things stuff place places part point case week month hour " +
            "minute second life world hand eye head side room door window table price cost money cash card account key keys data " +
            "file files page pages site web app apps tool tools system model models laptop computer tablet screen camera battery " +
            "charger box bag light power energy air heat cold hot warm cool fast slow easy hard simple quick real true false sure " +
            "maybe yes okay ok hello hi hey thanks please sorry "
            ).split(' ').filter { it.isNotBlank() }.toSet()

        val EVERYDAY = setOf(
            "will", "may", "mark", "bill", "grace", "rose", "art", "joy", "hope", "faith", "summer", "august", "april", "june", "sunny",
            "penny", "rich", "pat", "sue", "drew", "chase", "hunter", "mason", "carter", "parker", "reed", "lane", "dean", "grant", "frank",
            "miles", "chip", "dot", "gene", "guy", "herb", "iris", "ivy", "jade", "jean", "lily", "max", "olive", "pearl", "rob", "ruby",
            "sky", "star", "stone", "wade", "ward", "wren", "page", "bob", "jack", "nick", "angel", "christian", "crystal", "dawn", "eve",
        )
    }
}
