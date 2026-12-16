package app.geeg.mind

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The phone's playbook now comes from assets/mind/playbook.md (shared with the laptop), unchanged in content. */
class PlaybookFileTest {

    /** What Cues.kt held before the move to the file, word for word, plus the memory section (batch 1, docs/MIND_CHANGES.md). */
    private val before = listOf(
        """\b(calculate|how (much|many|long)|percent|total|average|divided|times|plus|minus|split)\b|\d+\s*[-+*/x]\s*\d+""" to
            "Numbers: list the numbers given, plan the steps, work them out one at a time, then check the result a second way.",
        """^(why|how (does|do|did|come|can))\b""" to
            "Why/how: first name the general principle behind it in one line, then apply it to this case.",
        """\b(research|look into|find out|what'?s the best|best way to)\b""" to
            "Research: split it into two or three smaller questions, answer each, compare, then give the answer with how sure you are and what's unknown.",
        """\b(remember|what('?s| is| was) my|did i (say|tell)|do you know my|forget)\b""" to
            "Saved facts: when two disagree, use the newest one and say it changed. If nothing is saved, say so plainly.",
        """\b(plan|organi[sz]e|schedule|roadmap|steps? (for|to)|project)\b""" to
            "Planning: name the goal, list at most three next steps, say which one comes first and why.",
        """\b(broken|not working|doesn'?t work|error|crash(es|ed)?|fix|bug|stuck|won'?t (start|turn|load|connect))\b""" to
            "Fixing: ask or assume what changed last, try the simplest likely cause first, one step at a time, and say how to check it worked.",
        """\b(buy|price|cost|cheap(est)?|worth it|deal|budget|order)\b""" to
            "Buying: say the best pick for cfg's need first, one alternative, and what would change the choice. No invented prices.",
        """\b(write|draft|reply to|text|message|email|word(ing)?)\b""" to
            "Writing for cfg: match cfg's casual voice, keep it short, give the finished text.",
        """\b(compare|vs\.?|versus|better|difference|pros and cons|which (one|is))\b""" to
            "Comparing: give the verdict first, then the one or two differences that matter. Say when you're unsure or facts may be out of date.",
    )

    @Test
    fun theFileGivesThePhoneExactlyWhatTheCodeHeld() {
        assertEquals(before, Playbook.sections())
        assertEquals(
            "Working through a task: know the goal, take the steps in order, check the result, then say what happened in one line.",
            Playbook.base,
        )
    }

    @Test
    fun workerOnlySectionsNeverReachThePhone() {
        assertTrue(Playbook.sections().none { it.second.startsWith("Coding") || it.second.startsWith("Checking") })
        assertNull(Playbook.sectionFor("hello there"))
    }

    @Test
    fun baseAndTheLongestSectionStayWithinThePhonesBudget() {
        // About 400 tokens at most for the phone: base plus one section, at roughly 4 characters a token.
        assertTrue(Playbook.base.length + Playbook.sections().maxOf { it.second.length } < 1_600)
    }
}
