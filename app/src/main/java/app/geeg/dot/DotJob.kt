package app.geeg.dot

import kotlinx.serialization.Serializable

/**
 * One piece of work the laptop is doing, or did, for cfg. [id] is the laptop app's own ("t12" for a
 * task, "j3" for a job split over the workers); [task] is what cfg asked, in his words.
 */
@Serializable
data class DotJob(
    val id: String,
    val task: String,
    val state: State,
    /** The laptop's own word for where the job is, sent back so the next look waits for a change. */
    val laptopState: String = "",
    val progress: String = "",
    /** The result, once it is done. */
    val text: String? = null,
    val error: String? = null,
    val startedAt: Long,
    val updatedAt: Long = startedAt,
    /** cfg has heard or opened the result. */
    val told: Boolean = false,
    /** How the laptop would run it (from its triage); used when it is sent again after cfg's yes. */
    val swarm: Boolean = false,
    val kind: String? = null,
    /** cfg's thumbs up or down, once given. */
    val rated: Boolean? = null,
    /** The short version of the result, said aloud; the first lines of [text] when there is none. */
    val spoken: String? = null,
    /** The page the result points to (the thing that was picked), to open or to buy from. */
    val link: String? = null,
    /** The model that wrote the result, when it was done on the phone. */
    val by: String? = null,
    /** The question a phone job is waiting on ("Tap "Place order" in Chrome?"), while it waits. */
    val ask: String? = null,
) {
    enum class State { WAITING_FOR_YES, WORKING, DONE, FAILED, CANCELLED }

    /** Still to be done or decided. */
    val open: Boolean get() = state == State.WORKING || state == State.WAITING_FOR_YES

    val title: String get() = Conductor.title(task, Conductor.SHOWN_TITLE_CHARS)

    /** Done by the phone itself ([PhoneWork]), not by the laptop: its ids start with "p", the laptop's with "t" or "j". */
    val onPhone: Boolean get() = id.startsWith("p")
}

/** What the conductor makes of one turn. */
sealed interface Turn {
    /** Geegee's whole reply; no model is asked. */
    data class Said(val text: String) : Turn

    /**
     * Said first; then the model answers the turn. With [doNow] the model gets that job with the
     * order to do it in this reply (see [Own]) instead of cfg's words as he said them.
     */
    data class Lead(val text: String, val doNow: String? = null) : Turn

    /**
     * A job the phone does itself, now, because there is no laptop to hand it to: the model gets
     * [task] with the order to give the result in this reply ([DotPrompt.DO_NOW]). Left to itself
     * the phone's model answered such a request with "I'll look into it" and nothing else.
     */
    data class Own(val task: String) : Turn

    /** Nothing for the conductor: the tools and the model carry on. */
    data object Pass : Turn
}
