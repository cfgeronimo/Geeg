package app.geeg.dot

import app.geeg.providers.ChatMessage

/**
 * Which lines of the conversation a call's prompt carries. The phone's model keeps what it read up
 * to the newest message and reuses it next turn only when the new prompt starts with exactly that
 * (llama/src/main/cpp/geeg_llama.cpp). The call used to send the last ten lines, so each turn the
 * prompt began one exchange later, nothing was reused and the whole prompt was read again: about
 * 20 s before the first word on the N30. Here the window keeps its first line and only grows; when
 * it is full (too many lines, or too much text for the model's 4,096 tokens) it jumps once to a few
 * lines from the end (one full read), and grows again from there.
 */
class CallWindow(private val max: Int = MAX, private val keep: Int = KEEP, private val maxChars: Int = MAX_CHARS) {
    private var anchor: ChatMessage? = null
    private var anchorAt = -1

    @Synchronized
    fun of(history: List<ChatMessage>): List<ChatMessage> {
        if (history.isEmpty()) return history
        // The newest line never counts. Between turns the window is asked with a stand-in for cfg's
        // next line (DotCallBrain.readAhead); the turn itself must start on the same line, however
        // long cfg's real line is, or what was read ahead is thrown away.
        fun earlier(from: Int) = (from until history.lastIndex).sumOf { history[it].text.length }
        var start = find(history)
        if (start < 0 || history.size - start > max || earlier(start) > maxChars) {
            start = if (start < 0 && history.size <= max && earlier(0) <= maxChars) 0 else (history.size - keep).coerceAtLeast(0)
            // Begin on something cfg said, not in the middle of an exchange.
            while (start > 0 && history[start].role != ChatMessage.Role.USER) start--
            // Lines so long that even these few are too much: begin on a later line of cfg's.
            while (earlier(start) > maxChars) {
                start = (start + 1..history.lastIndex).firstOrNull { history[it].role == ChatMessage.Role.USER } ?: break
            }
        }
        anchor = history[start]
        anchorAt = start
        return history.subList(start, history.size).toList()
    }

    /** Where the line the window started on is now: the same place, or further up after the call dropped old lines. */
    private fun find(history: List<ChatMessage>): Int {
        val line = anchor ?: return -1
        if (anchorAt in history.indices && history[anchorAt] == line) return anchorAt
        for (i in (anchorAt - 1).coerceAtMost(history.lastIndex) downTo 0) if (history[i] == line) return i
        return -1
    }

    companion object {
        /** Under the 20 lines a call keeps, so the line the window starts on is still there; a full read every seven exchanges. */
        const val MAX = 18
        const val KEEP = 4

        /**
         * About 1,500 tokens of earlier lines, as the chat keeps (OnPhoneClient.MAX_PROMPT_CHARS). The
         * phone's model has room for 4,096 tokens; a prompt over that fails the turn.
         */
        const val MAX_CHARS = 6_000
    }
}

/**
 * The background notes for one call (memory, personality, the time of day), made when the call
 * starts and kept as part of its one fixed system message. Made anew every turn and put inside
 * cfg's newest message, they cost the phone's model a few hundred tokens of reading per turn; in
 * the system message they are read once, while the greeting plays.
 */
class CallNotes {
    @Volatile private var made: List<String>? = null

    /** The call's system message: what [build] gives, joined into one. Built once per call. */
    inline fun get(build: () -> List<String>): List<String> = current() ?: keep(build())

    fun current(): List<String>? = made

    fun keep(system: List<String>): List<String> =
        listOf(system.filter { it.isNotBlank() }.joinToString("\n\n")).also { made = it }

    /** A call begins (or ended): the next one gets fresh notes. */
    fun newCall() {
        made = null
    }
}
