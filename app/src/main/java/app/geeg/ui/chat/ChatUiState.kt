package app.geeg.ui.chat

import app.geeg.providers.Provider
import app.geeg.router.Attempt

/** Everything the chat screen shows. [pick] is the model chip; null means Auto. */
data class ChatUiState(
    val items: List<ChatItem> = emptyList(),
    val pick: Provider? = null,
    val sending: Boolean = false,
    /** The answer so far while the phone model writes it; empty when not streaming. */
    val streaming: String = "",
    /** What Geeg is doing right now ("Checking memory and projects"); empty when it has said nothing yet. */
    val step: String = "",
    /** When the current reply started (ms), for the "12 s" next to the step. */
    val workingSince: Long = 0,
    /** Nothing has moved for a while: the screen offers Retry and Stop. */
    val stalled: Boolean = false,
    /** Phase 15 "where was I": what cfg last asked, shown when Geeg opens on an older conversation. */
    val resume: String? = null,
    val spentTodayMicros: Long = 0,
)

/** The last reply was stopped part-way, so Continue can pick it up. */
fun canContinue(items: List<ChatItem>): Boolean =
    items.lastOrNull() is ChatItem.Problem &&
        (items.getOrNull(items.size - 2) as? ChatItem.Answer)?.stopped == true

/** One row of the conversation. [id] is stable for the life of the chat. */
sealed interface ChatItem {
    val id: Long

    data class User(override val id: Long, val text: String) : ChatItem

    /** [attempts] lists the providers that were tried or skipped before [provider] answered. */
    data class Answer(
        override val id: Long,
        val text: String,
        val provider: Provider,
        val model: String,
        val attempts: List<Attempt>,
        /** Cut off by Stop; Continue picks it up from here. */
        val stopped: Boolean = false,
    ) : ChatItem

    /** The latest message got no answer. Always the last row; [attempts] is filled for [Kind.ALL_FAILED]. */
    data class Problem(
        override val id: Long,
        val kind: Kind,
        val attempts: List<Attempt> = emptyList(),
    ) : ChatItem {
        enum class Kind { NEEDS_KEY, ALL_FAILED, STOPPED, UNEXPECTED }
    }
}
