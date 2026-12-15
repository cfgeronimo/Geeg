package app.geeg.providers

import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext

/**
 * Put in the coroutine context of a router call to receive the answer's text while it is written.
 * Clients that can stream (the phone model) use it; the others answer whole and ignore it.
 */
class AnswerStream(val onText: (String) -> Unit) : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<AnswerStream>
}
