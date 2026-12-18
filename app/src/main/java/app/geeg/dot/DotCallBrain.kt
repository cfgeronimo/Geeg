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
    private val before: suspend (List<ChatMessage>) -> Turn,
) : CallBrain {

    override suspend fun reply(history: List<ChatMessage>, onText: (String) -> Unit): String {
        val turn = try {
            before(history)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Turn.Pass
        }
        return when (turn) {
            is Turn.Said -> turn.text.also(onText)
            is Turn.Lead -> {
                val lead = turn.text.trimEnd() + " "
                onText(lead)
                lead + inner.reply(history, onText)
            }
            Turn.Pass -> inner.reply(history, onText)
        }
    }

    override suspend fun warmUp() = inner.warmUp()
}
