package app.geeg.agent

import app.geeg.tools.WebSearch
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * cfg, Dec 18: "Find me the best budget phone for my phone swarm": it should use what it knows
 * about the swarm, do the research, explain why, and have the link ready to open.
 */
class ResearcherTest {

    private val asked = mutableListOf<Pair<Purpose, List<BrainMessage>>>()
    private var plan = """{"queries":["best budget android phone 8GB RAM","cheap phone for local AI models"]}"""
    private var written = "SPOKEN: Get the Moto G Power. It has the most memory for the money.\n" +
        "The Moto G Power is the pick: 8 GB of memory for 199 dollars [1], and its bootloader can be unlocked [2].\n" +
        "A used Pixel 7a is faster but costs more [2].\n" +
        "LINK: https://shop.example.com/moto-g-power"
    private var brainWorks = true

    private val brain = object : Brain {
        override suspend fun ready() = true
        override suspend fun ask(purpose: Purpose, messages: List<BrainMessage>, maxTokens: Int): BrainReply {
            asked += purpose to messages
            if (!brainWorks) return BrainReply.Failed(BrainReply.Why.UNREACHABLE, "none answered")
            val planning = messages.last().text.contains("search queries", ignoreCase = true)
            return BrainReply.Text(if (planning) plan else written, "NVIDIA", "kimi")
        }
    }

    private val searched = mutableListOf<String>()
    private val read = mutableListOf<String>()
    private var readable = true
    private var hits = listOf(
        WebSearch.Hit("Moto G Power review", "https://shop.example.com/moto-g-power", "8 GB RAM for 199 dollars."),
        WebSearch.Hit("Best budget phones", "https://reviews.example.org/best-budget", "The Pixel 7a is faster."),
        WebSearch.Hit("A video about phones", "https://www.youtube.com/watch?v=abc", "Watch now."),
    )
    private val web = object : Web {
        override suspend fun search(query: String, limit: Int): List<WebSearch.Hit> { searched += query; return hits }
        override suspend fun read(url: String, maxChars: Int): String? { read += url; return if (readable) "Full text of $url. ".repeat(30) else null }
    }

    private var notes = listOf("cfg's phone swarm: eight Android worker phones that each run a small local model.")
    private fun researcher() = Researcher(brain, web, recall = { notes }, private = Private(names = { setOf("Dana") }))

    private val task = "Find me the best budget phone for my phone swarm"

    @Test
    fun itSearchesReadsAndWritesAnAnswerWithItsSourcesAndTheLinkToOpen() = runTest {
        val steps = mutableListOf<String>()
        val report = researcher().run(task) { steps += it }!!

        assertEquals("Get the Moto G Power. It has the most memory for the money.", report.spoken)
        assertEquals("https://shop.example.com/moto-g-power", report.link)
        assertTrue(report.text.startsWith("The Moto G Power is the pick"))
        assertTrue(report.text.contains("Sources:\n[1] Moto G Power review — https://shop.example.com/moto-g-power\n[2] Best budget phones — https://reviews.example.org/best-budget"))
        assertFalse(report.text.contains("SPOKEN:") || report.text.contains("LINK:"))
        assertEquals(listOf("Working out what to look for", "Searching the web", "Reading 2 pages", "Writing it up"), steps)
        assertEquals(listOf("best budget android phone 8GB RAM", "cheap phone for local AI models"), searched)
        // A video is not read as a page.
        assertEquals(listOf("https://shop.example.com/moto-g-power", "https://reviews.example.org/best-budget"), read)
        assertEquals("kimi", report.model)
    }

    @Test
    fun whatCfgSavedAboutTheThingReachesTheWriterAndNothingPersonalDoes() = runTest {
        notes = listOf("cfg's phone swarm: eight Android worker phones that each run a small local model.", "Dana's birthday is in March.")
        researcher().run(task) {}
        val sent = asked.flatMap { it.second }.joinToString("\n") { it.text }
        assertTrue(sent.contains("eight Android worker phones"))
        assertFalse(sent.contains("Dana"))
    }

    @Test
    fun aSavedNoteThatHasNothingToDoWithTheTaskDoesNotGoAlong() = runTest {
        // What memory handed over for an earbuds job on the N30 on Dec 18: its nearest lines, none of them near.
        notes = listOf(
            "Opening Chrome and searching for cheap phones did not work: the task stopped after one step.",
            "A search for the best budget phone came back cut off in the middle of a sentence.",
            "cfg listens to music on the bus with wired earbuds that keep breaking.",
        )
        researcher().run("find me the best wireless earbuds under 50 dollars") {}
        val sent = asked.flatMap { it.second }.joinToString("\n") { it.text }
        assertTrue(sent.contains("wired earbuds that keep breaking"))
        assertFalse(sent.contains("Chrome"))
        assertFalse(sent.contains("cut off"))
        // Words that only ask or weigh ("best", "budget", "search") do not make a note bear on a task.
        assertTrue(Researcher.bearsOn("The phone swarm is eight worker phones.", "Find me the best budget phone for my phone swarm"))
        assertFalse(Researcher.bearsOn("A search for the best budget phone came back cut off.", "find me the best budget earbuds"))
        assertFalse(Researcher.bearsOn("", "find me the best budget earbuds"))
        // And with no note that bears on it, the writer is told nothing about notes at all.
        notes = notes.take(2)
        asked.clear()
        researcher().run("find me the best wireless earbuds under 50 dollars") {}
        assertFalse(asked.flatMap { it.second }.any { it.role != "system" && it.text.contains("saved that may matter") })
    }

    @Test
    fun cfgIsNotNamedToTheModelAndThePagesAreMarkedAsReadOnTheWeb() = runTest {
        researcher().run(task) {}
        val messages = asked.flatMap { it.second }
        assertFalse(messages.any { Regex("\\bcfg\\b", RegexOption.IGNORE_CASE).containsMatchIn(it.text) })
        assertTrue(messages.any { it.text.contains("The user's phone swarm: eight Android worker phones") })
        // The pages go as their own message, marked as public; the task and the notes do not.
        val writing = asked.last().second
        assertTrue(writing.last().fromWeb && writing.last().text.startsWith("Sources:"))
        assertTrue(writing.dropLast(1).none { it.fromWeb })
    }

    @Test
    fun theLinkMustBeOneOfThePagesThatWereFound() = runTest {
        written = "SPOKEN: Buy this.\nBecause.\nLINK: https://somewhere-else.example.net/deal"
        assertNull(researcher().run(task) {}!!.link)
        written = "SPOKEN: Buy this.\nBecause.\nLINK: none"
        assertNull(researcher().run(task) {}!!.link)
    }

    @Test
    fun pagesThatCannotBeReadLeaveTheSearchResultsOwnWordsToWorkFrom() = runTest {
        readable = false
        val report = researcher().run(task) {}!!
        val sources = asked.last().second.last().text
        assertTrue(sources.contains("8 GB RAM for 199 dollars."))
        assertTrue(report.text.contains("[1] Moto G Power review"))
    }

    @Test
    fun withNothingFoundItSaysItCouldNotCheckInsteadOfMakingSourcesUp() = runTest {
        hits = emptyList()
        val report = researcher().run(task) {}!!
        assertTrue(asked.last().second.joinToString(" ") { it.text }.contains("No sources could be found"))
        assertFalse(report.text.contains("Sources:"))
    }

    @Test
    fun aCodingJobGoesToTheCodingModelAndLeavesTheWebAlone() = runTest {
        written = "SPOKEN: Here's the script.\nimport os\nfor name in os.listdir('.'):\n    pass\nLINK: none"
        val steps = mutableListOf<String>()
        val report = researcher().run("write a python script that renames my photos by date") { steps += it }!!
        assertEquals(listOf(Purpose.CODE), asked.map { it.first })
        assertTrue(searched.isEmpty() && read.isEmpty())
        assertEquals(listOf("Writing the code"), steps)
        assertTrue(report.text.contains("import os"))
    }

    @Test
    fun whenNoModelAnswersThereIsNoReport() = runTest {
        brainWorks = false
        assertNull(researcher().run(task) {})
    }

    @Test
    fun thePlannersQueriesAreUsedOnlyWhenTheyAreUsable() = runTest {
        plan = "I think you should search for phones."
        researcher().run(task) {}
        // Its own words as the one search, when the plan is not the list that was asked for.
        assertEquals(listOf("best budget phone for my phone swarm"), searched)
    }
}
