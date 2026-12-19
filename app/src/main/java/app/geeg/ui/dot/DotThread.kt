package app.geeg.ui.dot

import app.geeg.call.CallPhase
import app.geeg.call.CallUiState
import app.geeg.conversation.Line
import app.geeg.dot.DotJob
import app.geeg.providers.ChatMessage
import app.geeg.ui.chat.ChatItem
import app.geeg.ui.chat.ChatUiState
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale

/**
 * What the conductor's screen shows, worked out from plain state so it can be tested without a
 * screen: the one thread (saved lines, then whatever is happening right now), the avatar's mood,
 * and the line under its name.
 */
object DotThread {

    sealed interface Row {
        /** A centred time, before the first line and after every long gap. */
        data class Time(val label: String) : Row

        /** cfg's line. [seen]: the last one, once Geegee has taken it up. */
        data class Mine(val id: Long, val text: String, val seen: Boolean) : Row

        /** Geegee's line. [job]: the laptop job whose result belongs under it. */
        data class Theirs(val id: Long, val text: String, val job: DotJob?) : Row

        /** cfg's words in a call that are not a saved line yet. */
        data class Hearing(val text: String) : Row

        /** Geegee's answer while it is being written or spoken. */
        data class Saying(val text: String) : Row

        /** The three dots, with what Geegee is doing when it has said. */
        data class Working(val step: String) : Row

        /** The last typed message got no answer. */
        data class Trouble(val kind: ChatItem.Problem.Kind) : Row
    }

    enum class Mood { IDLE, LISTENING, THINKING, SPEAKING, WORKING, ASKING, TROUBLE }

    /** A gap this long between two lines gets a time of its own. */
    private const val GAP_MS = 30 * 60 * 1000L

    /**
     * A line's link to its job. A laptop job is "t12" or "j7"; a job done on the phone is "p" and the time it
     * started in milliseconds. The phone's were not taken for a job's at first (N30, Dec 18): their line showed
     * the two spoken sentences and an "Open the result" button, and the result itself nowhere in the thread.
     */
    private val JOB_LINK = Regex("""\n?\[[^\]]*]\(geeg://job/([tjp]\d{1,16})\)""")

    /** [text] without its link to a laptop job, and that job's id when there is one. */
    fun jobLink(text: String): Pair<String, String?> {
        val match = JOB_LINK.find(text) ?: return text to null
        return text.replace(JOB_LINK, "").trim() to match.groupValues[1]
    }

    fun rows(lines: List<Line>, jobs: List<DotJob>, chat: ChatUiState, call: CallUiState, zone: ZoneId, now: Long): List<Row> {
        val out = ArrayList<Row>(lines.size + 4)
        val inCall = call.active
        val state = call.call
        val lastMine = lines.lastOrNull { it.message.role == ChatMessage.Role.USER }
        val lastTheirs = lines.lastOrNull { it.message.role == ChatMessage.Role.ASSISTANT }
        val busy = chat.sending || inCall && state.phase != CallPhase.LISTENING
        var previous: Line? = null
        for (line in lines) {
            val before = previous
            if (before == null || line.atMillis - before.atMillis >= GAP_MS || !sameDay(before.atMillis, line.atMillis, zone)) {
                out += Row.Time(timeLabel(line.atMillis, now, zone))
            }
            previous = line
            if (line.message.role == ChatMessage.Role.USER) {
                val answered = line === lastMine && (busy || lastTheirs != null && lastTheirs.id > line.id)
                out += Row.Mine(line.id, line.message.text, seen = answered)
            } else {
                val (text, jobId) = jobLink(line.message.text)
                out += Row.Theirs(line.id, text, jobId?.let { id -> jobs.firstOrNull { it.id == id } })
            }
        }
        if (inCall) {
            // The call saves cfg's line once Geegee starts to answer, and Geegee's when it has been said.
            val heard = state.heard.trim()
            if (heard.isNotEmpty() && heard != lastMine?.message?.text?.trim()) out += Row.Hearing(heard)
            val said = state.said.trim()
            when (state.phase) {
                CallPhase.LISTENING -> Unit
                CallPhase.THINKING -> out += Row.Working(state.step)
                CallPhase.SPEAKING -> when {
                    said.isEmpty() -> out += Row.Working(state.step)
                    said != lastTheirs?.message?.text?.let { jobLink(it).first } -> out += Row.Saying(said)
                }
            }
        } else if (chat.sending) {
            out += if (chat.streaming.isNotBlank()) Row.Saying(chat.streaming) else Row.Working(chat.step)
        } else if (lines.lastOrNull()?.message?.role != ChatMessage.Role.ASSISTANT) {
            // Only while cfg's last line is still unanswered; a later answer (a call, a result) clears it.
            (chat.items.lastOrNull() as? ChatItem.Problem)?.let { out += Row.Trouble(it.kind) }
        }
        return out
    }

    private fun sameDay(a: Long, b: Long, zone: ZoneId): Boolean =
        Instant.ofEpochMilli(a).atZone(zone).toLocalDate() == Instant.ofEpochMilli(b).atZone(zone).toLocalDate()

    private val CLOCK = DateTimeFormatter.ofPattern("h:mm a", Locale.US)
    private val WEEKDAY = DateTimeFormatter.ofPattern("EEE h:mm a", Locale.US)
    private val DATE = DateTimeFormatter.ofPattern("MMM d, h:mm a", Locale.US)

    /** "Today 8:30 AM", "Yesterday 9:41 AM", "Tue 9:05 PM" within the week, then "Dec 10, 9:05 PM". */
    fun timeLabel(at: Long, now: Long, zone: ZoneId): String {
        val time = Instant.ofEpochMilli(at).atZone(zone)
        val days = ChronoUnit.DAYS.between(time.toLocalDate(), Instant.ofEpochMilli(now).atZone(zone).toLocalDate())
        return when {
            days <= 0L -> "Today " + CLOCK.format(time)
            days == 1L -> "Yesterday " + CLOCK.format(time)
            days < 7L -> WEEKDAY.format(time)
            else -> DATE.format(time)
        }
    }

    /** A call's length as it is shown beside the name: "02:34". */
    fun clock(millis: Long): String {
        val seconds = (millis / 1000).coerceAtLeast(0)
        return "%02d:%02d".format(Locale.US, seconds / 60, seconds % 60)
    }

    fun mood(call: CallUiState, chat: ChatUiState, jobs: List<DotJob>): Mood = when {
        call.problem != null -> Mood.TROUBLE
        call.starting -> Mood.THINKING
        call.active && call.call.paused -> Mood.IDLE
        call.active -> when (call.call.phase) {
            CallPhase.LISTENING -> Mood.LISTENING
            CallPhase.THINKING -> Mood.THINKING
            CallPhase.SPEAKING -> if (call.call.said.isBlank()) Mood.THINKING else Mood.SPEAKING
        }
        chat.sending -> Mood.THINKING
        jobs.any { it.state == DotJob.State.WAITING_FOR_YES } -> Mood.ASKING
        jobs.any { it.state == DotJob.State.WORKING } -> Mood.WORKING
        else -> Mood.IDLE
    }

    /** The line under the name: what Geegee is doing, in a few words. */
    fun status(call: CallUiState, chat: ChatUiState, jobs: List<DotJob>): String {
        val working = jobs.filter { it.state == DotJob.State.WORKING }
        return when {
            call.problem != null -> "Couldn't start the call"
            call.starting -> "Getting ready to listen…"
            call.active && call.call.paused -> "Muted · Tap the mic to carry on"
            call.active -> when (mood(call, chat, jobs)) {
                Mood.LISTENING -> "Listening"
                Mood.SPEAKING -> "Speaking"
                else -> call.call.step.ifBlank { "Thinking…" }
            }
            chat.sending -> chat.step.takeIf { it.isNotBlank() && it != app.geeg.providers.Steps.WRITING } ?: "Thinking…"
            jobs.any { it.state == DotJob.State.WAITING_FOR_YES } -> "Needs your yes"
            working.size == 1 -> working[0].title
            working.size > 1 -> "Working on ${working.size} things"
            else -> "Active"
        }
    }
}
