package app.geeg.tools

import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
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
}
