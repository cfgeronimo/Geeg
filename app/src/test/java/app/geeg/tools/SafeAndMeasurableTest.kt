package app.geeg.tools

import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class SafeAndMeasurableTest {

    @get:Rule
    val dir = TemporaryFolder()

    private class Stuck : Tool {
        override val name = "device.stuck"
        override val group = ToolGroup.PHONE
        override val description = "Never finishes."
        override val params = emptyList<Param>()
        override suspend fun run(args: Map<String, String>): ToolResult = awaitCancellation()
    }

    @Test
    fun aStuckToolIsStoppedAndLogged() = runTest {
        val log = ToolLog(dir.newFile("log.tsv")) { 42L }
        val runner = ToolRunner(ToolRegistry(listOf(Stuck())), ToolRules()) { _, _ -> null }
        runner.toolTimeoutMillis = 1_000
        runner.onRan = log::add
        val outcome = runner.runCall(ToolCall("device.stuck", emptyMap()))
        val result = (outcome as ToolRunner.Outcome.Ran).result
        assertEquals(false, result.ok)
        assertEquals("That took too long, so I stopped it.", result.spoken)
        val line = log.recent().single().split('\t')
        assertEquals(listOf("42", "device.stuck", "failed"), line.take(3))
    }

    @Test
    fun theLogKeepsOnlyTheNewestLines() {
        val log = ToolLog(dir.newFile("log2.tsv"))
        repeat(700) { log.add(ToolCall("t.$it", emptyMap()), ToolResult.done("ok"), 1) }
        val lines = log.recent(1_000)
        assertTrue(lines.size in 500..600)
        assertTrue(lines.last().contains("t.699"))
    }

    @Test
    fun smallTalkNeverGoesToAModelPickedTool() = runTest {
        var asked = 0
        val clock = object : Tool {
            override val name = "time.now"
            override val group = ToolGroup.TIME_MATH
            override val description = "The time."
            override val params = emptyList<Param>()
            override suspend fun run(args: Map<String, String>) = ToolResult.done("It's noon.")
        }
        val runner = ToolRunner(ToolRegistry(listOf(clock)), ToolRules()) { _, _ -> asked++; """{"tool":"time.now","args":{}}""" }
        assertTrue(runner.handle("what day is it") is ToolRunner.Outcome.Ran) // control: the model path still works
        asked = 0
        assertEquals(ToolRunner.Outcome.NotATool, runner.handle("how was your day"))
        assertEquals(ToolRunner.Outcome.NotATool, runner.handle("hey geeg, how's it going today"))
        assertEquals(0, asked)
    }

    @Test
    fun writingAndPlanningRequestsNeverGoToAModelPickedTool() = runTest {
        var asked = 0
        val calc = object : Tool {
            override val name = "calc.eval"
            override val group = ToolGroup.TIME_MATH
            override val description = "Maths."
            override val params = emptyList<Param>()
            override suspend fun run(args: Map<String, String>) = ToolResult.done("That's 5.")
        }
        val runner = ToolRunner(ToolRegistry(listOf(calc)), ToolRules()) { _, _ -> asked++; """{"tool":"calc.eval","args":{}}""" }
        listOf(
            "Write a short plan for a beach day",
            "Can you explain why the sky is blue during the day",
            "give me a quick plan for this week",
            "Plan my day tomorrow",
            "summarize the last hour of work",
        ).forEach { assertEquals(it, ToolRunner.Outcome.NotATool, runner.handle(it)) }
        assertEquals(0, asked)
        // Writing a note, text or reminder is still tool work.
        listOf("write a note about the day", "draft a text to mom for today", "write me a reminder for this week")
            .forEach { assertFalse(it, ToolRunner.notATool(it)) }
    }

    @Test
    fun aVideoRequestGetsAnHonestAnswerEvenWhenTheModelPicksSpotify() = runTest {
        // On the N30 (Dec 16) the rule skipped "play a movie" but the model-picked tool was
        // spotify.play again: "Playing movie on Spotify." and Spotify opened.
        val played = mutableListOf<String>()
        val spotify = object : Tool {
            override val name = "spotify.play"
            override val group = ToolGroup.MEDIA
            override val description = "Plays music in Spotify."
            override val params = listOf(Param("query", Param.Type.TEXT, "what to play"))
            override suspend fun run(args: Map<String, String>): ToolResult {
                played += args["query"].orEmpty()
                return ToolResult.done("Playing ${args["query"]} on Spotify.")
            }
        }
        val runner = ToolRunner(ToolRegistry(listOf(spotify)), ToolRules()) { _, _ -> """{"tool":"spotify.play","args":{"query":"movie"}}""" }
        listOf("play a movie", "Play the next episode", "can you put on a movie", "watch a film on the tv").forEach {
            val outcome = runner.handle(it)
            assertTrue("$it -> $outcome", outcome is ToolRunner.Outcome.Cancelled)
            assertEquals(ToolRunner.VIDEO_REPLY, (outcome as ToolRunner.Outcome.Cancelled).spoken)
        }
        assertTrue(played.isEmpty())
        // Music still plays, and "on spotify" is cfg's call.
        assertTrue(runner.handle("play Hey Jude") is ToolRunner.Outcome.Ran)
        assertTrue(runner.handle("play the movie soundtrack on spotify") is ToolRunner.Outcome.Ran)
        assertEquals(listOf("Hey Jude", "the movie soundtrack"), played)
    }

    @Test
    fun filmRequestsGoToTheLinkedLaptopAndMusicStaysOnThePhone() = runTest {
        val played = mutableListOf<String>()
        val spotify = object : Tool {
            override val name = "spotify.play"
            override val group = ToolGroup.MEDIA
            override val description = "Plays music in Spotify."
            override val params = listOf(Param("query", Param.Type.TEXT, "what to play"))
            override suspend fun run(args: Map<String, String>): ToolResult {
                played += args["query"].orEmpty()
                return ToolResult.done("Playing ${args["query"]} on Spotify.")
            }
        }
        val runner = ToolRunner(ToolRegistry(listOf(spotify)), ToolRules()) { _, _ -> """{"tool":"spotify.play","args":{"query":"movie"}}""" }
        val sent = mutableListOf<String>()
        runner.media = { sent += it; "Playing Heat on the Apple TV." }

        val movie = runner.handle("play a movie")
        assertEquals("Playing Heat on the Apple TV.", (movie as ToolRunner.Outcome.Cancelled).spoken)
        assertEquals(listOf("play a movie"), sent)
        assertTrue(runner.handle("play Hey Jude") is ToolRunner.Outcome.Ran)
        assertEquals(listOf("play a movie"), sent)
        assertEquals(listOf("Hey Jude"), played)

        // Laptop not linked or not answering: the honest phone reply, still not Spotify.
        runner.media = { null }
        assertEquals(ToolRunner.VIDEO_REPLY, (runner.handle("play a movie") as ToolRunner.Outcome.Cancelled).spoken)
        assertEquals(listOf("Hey Jude"), played)
    }

    @Test
    fun openMoonfinAndPlayAFilmGoesToTheLaptopNotToAppOpen() = runTest {
        // cfg, Dec 15: "Open moonfin and play Grand Budapest Hotel" failed twice with app.open.
        val opened = mutableListOf<String>()
        val appOpen = object : Tool {
            override val name = "app.open"
            override val group = ToolGroup.PHONE
            override val description = "Opens an app."
            override val params = listOf(Param("name", Param.Type.TEXT, "which app"))
            override suspend fun run(args: Map<String, String>): ToolResult {
                opened += args["name"].orEmpty()
                return ToolResult.failed("I can't find an app called ${args["name"]}.")
            }
        }
        val runner = ToolRunner(ToolRegistry(listOf(appOpen)), ToolRules()) { _, _ -> null }
        val sent = mutableListOf<String>()
        runner.media = { sent += it; "Playing The Grand Budapest Hotel on the Apple TV." }

        val o = runner.handle("Open moonfin and play Grand Budapest Hotel")
        assertEquals("Playing The Grand Budapest Hotel on the Apple TV.", (o as ToolRunner.Outcome.Cancelled).spoken)
        assertEquals(listOf("Open moonfin and play Grand Budapest Hotel"), sent)
        assertTrue(opened.isEmpty())
        // Opening an app is still just that.
        assertTrue(runner.handle("open spotify") is ToolRunner.Outcome.Ran)
        assertEquals(listOf("spotify"), opened)
        assertEquals(1, sent.size)
    }

    @Test
    fun playAMovieIsNotSentToSpotify() {
        val rules = ToolRules()
        listOf("play a movie", "play the movie Heat", "play the next episode", "play Heat on the tv")
            .forEach { assertTrue(it, rules.matches(it).none { c -> c.tool == "spotify.play" }) }
        assertEquals("spotify.play", rules.match("play Hey Jude")?.tool)
        assertEquals("spotify.play", rules.match("play the movie soundtrack on spotify")?.tool)
    }
}
