package app.geeg.mind

import app.geeg.TestDataStore
import app.geeg.assist.AssistSettingsStore
import app.geeg.local.LOCAL_SYSTEM_PROMPT
import app.geeg.providers.ChatMessage
import app.geeg.tools.Note
import app.geeg.tools.NotesStore
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class MindTest {

    @get:Rule
    val store = TestDataStore()

    private val notes = object : NotesStore {
        val all = mutableListOf(Note(1, "my sister's birthday is March 3", 0))
        override fun add(text: String, at: Long) = (all.size + 1L).also { all += Note(it, text, at) }
        override fun search(query: String, limit: Int) = all.take(limit)
        override fun recent(limit: Int) = all.takeLast(limit)
        override fun delete(id: Long) = all.removeIf { it.id == id }
    }
    private var clock = 1000L
    private val mind = Mind(MemoryProjects(), notes, now = { clock++ })

    private fun user(text: String) = ChatMessage(ChatMessage.Role.USER, text)

    @Test
    fun projectLifecycle() {
        assertTrue(mind.handle("Start a project called garage shelves")!!.startsWith("Started the project Garage shelves"))
        assertEquals("Added \"buy brackets\" to Garage shelves. 1 open.", mind.handle("add buy brackets to garage shelves"))
        mind.handle("add task cut the boards")
        assertEquals("Noted for Garage shelves: oak, not pine.", mind.handle("We decided oak, not pine."))
        assertTrue(mind.handle("I finished the brackets")!!.startsWith("Marked \"buy brackets\" done. 1 left"))
        val where = mind.handle("Where were we?")!!
        assertTrue(where, where.startsWith("We were working on Garage shelves."))
        assertTrue(where, where.contains("Done: buy brackets.") && where.contains("Still open: cut the boards.") && where.contains("Last decision: oak, not pine."))
        assertEquals("Your projects: Garage shelves (1 open).", mind.handle("list my projects"))
    }

    @Test
    fun switchesBetweenProjects() {
        mind.handle("new project garden")
        mind.handle("new project Geeg app")
        val back = mind.handle("let's work on the garden")!!
        assertTrue(back, back.startsWith("Back on Garden."))
        mind.handle("add task plant tomatoes")
        assertTrue(mind.handle("what's left on garden")!!.contains("plant tomatoes"))
    }

    @Test
    fun leavesOrdinaryTalkAlone() {
        assertNull(mind.handle("what's the weather tomorrow"))
        assertNull(mind.handle("add milk to the shopping list"))
        assertNull(mind.handle("tell me a joke"))
        assertNull(mind.handle("where were we")) // no project yet: the model and history answer
    }

    @Test
    fun contextHasNotesProjectAndOlderRequests() {
        mind.handle("new project garden")
        mind.handle("add task plant tomatoes")
        val history = (1..10).map { user("question $it") } + user("when is my sister's birthday")
        val context = mind.context(history)!!
        assertTrue(context, context.contains("March 3"))
        assertTrue(context, context.contains("Current project: Garden; open: plant tomatoes"))
        assertTrue(context, context.contains("question 1"))
    }

    @Test
    fun percentChainsGetTheMultiplyHint() = runTest {
        val settings = AssistSettingsStore(store.dataStore)
        settings.set(settings.get().copy(projectsMemory = true, smartConversation = true))
        val layer = MindLayer(mind, settings)
        // Batch 1, Dec 16: "20% off then 10% tax" was answered as 8% less (it is 12% less).
        val chain = layer.system(listOf(user("a jacket is 20% off then 10% tax, how much less than full price do I pay?")))
        assertTrue(chain[1], chain[1].contains("multiply, don't add"))
        val single = layer.system(listOf(user("which is cheaper per ounce, 12 oz for 3 dollars or 20 oz for 4.50?")))
        assertTrue(single[1], single[1].contains("This one is harder"))
        assertTrue(single[1], !single[1].contains("multiply, don't add"))
    }

    @Test
    fun layerFollowsTheSwitches() = runTest {
        val settings = AssistSettingsStore(store.dataStore)
        val layer = MindLayer(mind, settings)
        val talk = listOf(user("start a project called garden"))
        assertNull(layer.answer(talk))
        assertEquals(listOf(LOCAL_SYSTEM_PROMPT), layer.system(talk))

        settings.set(settings.get().copy(projectsMemory = true, smartConversation = true))
        assertTrue(layer.answer(talk)!!.startsWith("Started the project Garden"))
        val system = layer.system(listOf(user("what next")), "CALL RULES")
        assertEquals(Persona.PROMPT + "\nCALL RULES", system[0])
        assertTrue(system[1], system[1].contains("Current project: Garden"))
    }

    @Test
    fun aMemoryQuestionPutsTheLaptopsMatchesInFrontOfTheModelAndOthersDoNotAsk() = runTest {
        val settings = AssistSettingsStore(store.dataStore)
        settings.set(settings.get().copy(projectsMemory = true, smartConversation = true))
        var asked = 0
        val layer = MindLayer(mind, settings, recall = { asked++; listOf(LaptopRecall.Hit("shelves are 40 cm deep", "chat", 0.8, null)) })

        val system = layer.system(listOf(user("what did I decide about the shelves?")))
        assertTrue(system[1], system[1].contains("(past chat) shelves are 40 cm deep"))
        layer.system(listOf(user("what's the weather")))
        assertEquals(1, asked)

        // A laptop search that throws never breaks the answer.
        val broken = MindLayer(mind, settings, recall = { error("laptop away") })
        assertEquals(2, broken.system(listOf(user("what did I decide about the shelves?"))).size)
    }

    @Test
    fun geegLooksDeeperByItselfAndWhenAsked() = runTest {
        val settings = AssistSettingsStore(store.dataStore)
        settings.set(settings.get().copy(projectsMemory = true, smartConversation = true))
        val asked = mutableListOf<String>()
        val layer = MindLayer(mind, settings, recall = { asked += it; listOf(LaptopRecall.Hit("Sam is the plumber, 555 0100", "memory", 0.8, null)) })

        // A plain question about a person: a quick look.
        val quick = layer.system(listOf(user("what do you know about Sam")))[1]
        assertTrue(quick, quick.contains("From cfg's saved memory"))
        assertFalse(layer.lookingFurther)
        // The model said it doesn't know after that quick look: one deeper look is worth it.
        assertTrue(layer.deeperWouldHelp("what do you know about Sam", "I don't have a note about Sam."))
        assertFalse(layer.deeperWouldHelp("what do you know about Sam", "Sam is the plumber."))
        val second = layer.deeper { layer.system(listOf(user("what do you know about Sam")))[1] }
        assertTrue(second, second.contains("You looked further"))
        assertTrue(layer.lookingFurther)
        // Already deep: no third look.
        assertFalse(layer.deeperWouldHelp("what do you know about Sam", "I don't have a note about Sam."))

        // "look further" searches the earlier question again, not the words "look further".
        layer.system(listOf(user("what do you know about Sam")))
        val again = layer.system(listOf(user("what do you know about Sam"), ChatMessage(ChatMessage.Role.ASSISTANT, "The plumber."), user("look further")))[1]
        assertEquals("what do you know about Sam", asked.last())
        assertTrue(again, again.contains("cfg asked you to look further into: \"what do you know about Sam\""))
        assertTrue(again, again.contains("You looked further"))

        // A decision question goes deep from the start; a command searches nothing and ends the thread of "look further".
        layer.system(listOf(user("what did I decide about the shelves?")))
        assertTrue(layer.lookingFurther)
        val before = asked.size
        layer.system(listOf(user("what's the weather")))
        assertFalse(layer.lookingFurther)
        layer.system(listOf(user("look further")))
        assertEquals(before, asked.size)
    }
}
