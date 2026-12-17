package app.geeg.tools

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class SavedRoutineTest {

    @get:Rule
    val dir = TemporaryFolder()

    private class Light : Tool {
        var runs = 0
        override val name = "device.level"
        override val group = ToolGroup.PHONE
        override val description = "Sets a level."
        override val params = listOf(Param("percent", Param.Type.TEXT, "percent"))
        override suspend fun run(args: Map<String, String>): ToolResult { runs++; return ToolResult.done("Set to ${args["percent"]}.") }
    }

    @Test
    fun workedStepsBecomeARoutineThatSurvivesARestart() = runTest {
        val light = Light()
        val file = java.io.File(dir.root, "routines.tsv")
        val routines = Routines(store = RoutineStore.InFile(file))
        val registry = ToolRegistry(listOf(light, RoutineRun(routines)))
        var clock = 0L
        val runner = ToolRunner(registry, ToolRules()) { _, _ -> null }.also { it.now = { clock }; routines.runner = it }

        runner.runCall(ToolCall("device.level", mapOf("percent" to "10")))
        clock = 60_000
        runner.runCall(ToolCall("device.level", mapOf("percent" to "30 & more=x")))
        assertEquals(2, runner.recentCalls().size)
        routines.save("Movie night", runner.recentCalls())

        val again = Routines(store = RoutineStore.InFile(file))
        assertEquals(listOf("10", "30 & more=x"), again.find("movie night")!!.map { it.args["percent"] })
        val o = runner.runCall(ToolCall("routine.run", mapOf("name" to "movie night")))
        assertEquals("Set to 10. Set to 30 & more=x.", (o as ToolRunner.Outcome.Ran).result.spoken)
        assertEquals(4, light.runs)
        assertTrue(runner.recentCalls(withinMillis = 1).all { it.tool == "device.level" })
    }
}
