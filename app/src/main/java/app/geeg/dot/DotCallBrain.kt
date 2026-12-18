package app.geeg.dot

import app.geeg.call.CallBrain
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.CancellationException

/**
 * The call's brain with the conductor in front: [before] gets each turn first (the conductor's own
 * answers, the phone's tools, a hand-off to the laptop); only a turn it passes reaches the model on
 * the phone, which keeps the conversation going while the laptop works. A [before] that fails never
 * costs the turn: the model answers as if it had passed.
 */
class DotCallBrain(
    private val inner: CallBrain,
    /** Which lines of the call the model gets (see [CallWindow]); all of them unless given. */
    private val window: (List<ChatMessage>) -> List<ChatMessage> = { it },
    /** True when the model may read the call ahead between turns ([readAhead]); off unless given. */
    private val readsAhead: () -> Boolean = { false },
    private val before: suspend (List<ChatMessage>) -> Turn,
) : CallBrain {

    override suspend fun reply(history: List<ChatMessage>, onText: (String) -> Unit): String {
        val turn = try {
            before(history)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            // The model answers instead; the log says why, so a rule that breaks is not mistaken for one that did not match.
            app.geeg.call.CallLog.problem("the conductor failed on this turn", e)
            Turn.Pass
        }
        return when (turn) {
            is Turn.Said -> turn.text.also(onText)
            is Turn.Lead -> {
                val lead = turn.text.trimEnd() + " "
                onText(lead)
                val seen = window(history)
                lead + inner.reply(turn.doNow?.let { doNow(seen, it) } ?: seen, onText)
            }
            is Turn.Own -> inner.reply(doNow(window(history), turn.task), onText)
            Turn.Pass -> inner.reply(window(history), onText)
        }
    }

    companion object {
        /** [history] with cfg's last line replaced by [task] and the order to do it in this reply. */
        fun doNow(history: List<ChatMessage>, task: String): List<ChatMessage> {
            val last = history.indexOfLast { it.role == ChatMessage.Role.USER }
            val order = ChatMessage(ChatMessage.Role.USER, task + "\n" + DotPrompt.DO_NOW)
            return if (last < 0) history + order else history.take(last) + order + history.drop(last + 1)
        }
    }

    override suspend fun warmUp() = inner.warmUp()

    /**
     * Between turns the model reads the lines its next turn will get: this call and one more line of
     * cfg's, not known yet. The window is asked with a stand-in for it, so a window that is full jumps
     * now, while nobody waits, and the turn itself starts on the same line.
     */
    override suspend fun readAhead(history: List<ChatMessage>) {
        if (!readsAhead()) return
        val next = window(history + ChatMessage(ChatMessage.Role.USER, app.geeg.local.PhoneWarm.NEXT))
        inner.readAhead(next.dropLast(1))
    }
}
