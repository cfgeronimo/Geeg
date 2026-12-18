package app.geeg.dot

import app.geeg.providers.ChatMessage
import app.geeg.providers.ChatMessage.Role
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The phone's model reuses what it read last turn only when the new prompt starts with exactly the
 * same text. In a call the prompt was the last ten lines, so every turn it began one exchange later
 * and the whole prompt was read again (N30, Dec 18: 1,101 tokens, 0 reused, 22 s before the first
 * word). These keep the start of a call's prompt still.
 */
class CallWindowTest {

    private fun line(i: Int) = ChatMessage(if (i % 2 == 0) Role.USER else Role.ASSISTANT, "line $i")
    private fun lines(range: IntRange) = range.map(::line)

    @Test
    fun aShortConversationIsGivenWhole() {
        assertEquals(lines(0..4), CallWindow().of(lines(0..4)))
    }

    @Test
    fun asTheCallGoesOnTheWindowKeepsItsStartAndOnlyGrows() {
        val window = CallWindow(max = 10, keep = 4)
        val first = window.of(lines(0..6))
        val second = window.of(lines(0..8))
        assertEquals(lines(0..6), first)
        assertEquals(lines(0..8), second)
        assertEquals(first, second.take(first.size))
    }

    @Test
    fun whenItIsFullItJumpsOnceToAFewLinesAndThenGrowsAgainFromThere() {
        val window = CallWindow(max = 10, keep = 4)
        window.of(lines(0..8))
        // 11 lines is one too many: the window restarts on a line of cfg's, a few from the end.
        val jumped = window.of(lines(0..10))
        assertEquals(lines(6..10), jumped)
        assertEquals(Role.USER, jumped.first().role)
        // The next turns start at the same line, so the model's saved reading still fits.
        assertEquals(lines(6..12), window.of(lines(0..12)))
        assertEquals(lines(6..14), window.of(lines(0..14)))
    }

    @Test
    fun aConversationThatIsAlreadyLongStartsAFewLinesFromItsEnd() {
        val window = CallWindow(max = 10, keep = 4)
        val got = window.of(lines(0..40))
        assertTrue(got.size in 4..5)
        assertEquals(line(40), got.last())
        assertEquals(Role.USER, got.first().role)
    }

    @Test
    fun whenTheCallForgetsTheLineItStartedOnItStartsAgainFromWhatIsLeft() {
        val window = CallWindow(max = 10, keep = 4)
        window.of(lines(0..6))
        // The call keeps only its newest lines; here the old start is gone.
        val got = window.of(lines(20..26))
        assertEquals(lines(20..26), got)
        assertEquals(lines(20..28), window.of(lines(20..28)))
    }

    private fun long(i: Int) = ChatMessage(if (i % 2 == 0) Role.USER else Role.ASSISTANT, "x".repeat(300) + i)

    @Test
    fun longLinesMakeItJumpBeforeThePhonesModelRunsOutOfRoom() {
        // The phone's model has room for about 4,000 tokens; a prompt over that fails the turn.
        val window = CallWindow(max = 18, keep = 4, maxChars = 1_000)
        val all = (0..8).map(::long)
        assertEquals(all.take(3), window.of(all.take(3)))
        // Six long lines in front of the newest are too much: it restarts on a later line of cfg's.
        val jumped = window.of(all.take(7))
        assertEquals(all.subList(4, 7), jumped)
        assertEquals(Role.USER, jumped.first().role)
        // And grows again from there.
        assertEquals(all.subList(4, 8), window.of(all.take(8)))
    }

    @Test
    fun theNewestLineNeverDecidesSoReadingAheadPicksTheSameStartAsTheTurnItself() {
        // Between turns the model reads the call with a stand-in for cfg's next line; the turn itself
        // must start on the same line however long cfg's real line is, or that reading was for nothing.
        val earlier = (0..5).map { ChatMessage(if (it % 2 == 0) Role.USER else Role.ASSISTANT, "y".repeat(150) + it) }
        val ahead = CallWindow(max = 18, keep = 4, maxChars = 1_000).of(earlier + ChatMessage(Role.USER, "…"))
        val turn = CallWindow(max = 18, keep = 4, maxChars = 1_000).of(earlier + ChatMessage(Role.USER, "z".repeat(500)))
        assertEquals(earlier, ahead.dropLast(1))
        assertEquals(earlier, turn.dropLast(1))
    }

    @Test
    fun theNotesOfACallAreMadeOnceAndAgainForTheNextCall() {
        var made = 0
        val notes = CallNotes()
        val build: () -> List<String> = { made++; listOf("base", "keep in mind $made") }
        assertEquals(listOf("base\n\nkeep in mind 1"), notes.get(build))
        assertEquals(listOf("base\n\nkeep in mind 1"), notes.get(build))
        assertEquals(1, made)
        notes.newCall()
        assertEquals(listOf("base\n\nkeep in mind 2"), notes.get(build))
    }
}
