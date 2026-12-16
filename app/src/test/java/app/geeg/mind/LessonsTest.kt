package app.geeg.mind

import app.geeg.TestDataStore
import app.geeg.assist.AssistSettingsStore
import app.geeg.providers.ChatMessage
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class LessonsTest {

    @get:Rule
    val store = TestDataStore()

    private val day = 24 * 60 * 60 * 1000L

    @Test
    fun correctionsAndToolFailuresBecomeLessons() {
        val memory = MemoryItems()
        val lessons = Lessons(memory) { 5L }
        assertTrue(lessons.fromCorrection("Playing Jelly Fin on Spotify.", "No, I said Jellyfin, the movie app"))
        assertFalse(lessons.fromCorrection("It's sunny.", "great, thanks"))
        assertFalse(lessons.fromCorrection(null, "no, wrong"))
        // Finish plan 7.8 (H15): polite or new-topic replies that start like a correction save nothing.
        for (reply in listOf("No, thanks", "no thank you", "Nope, that's all", "No worries", "Actually, what's the weather?", "actually can you set a timer", "Actually, is it going to rain")) {
            assertFalse(reply, lessons.fromCorrection("It's sunny.", reply))
        }
        assertTrue(lessons.fromCorrection("It's sunny.", "Actually, I meant tomorrow"))
        lessons.fromToolFailure("turn on the torch", "device.torch", "That didn't work.")
        val all = memory.list(MemoryCategory.LESSON, 10)
        assertEquals(3, all.size) // Jellyfin, "Actually, I meant tomorrow", the torch failure
        assertTrue(memory.search("open jellyfin").first().text.contains("Jellyfin, the movie app"))
    }

    @Test
    fun reflectionMergesRepeatsAndDropsOldUnusedLessons() {
        val memory = MemoryItems()
        memory.add(MemoryCategory.LESSON, "same", 39 * day)
        memory.add(MemoryCategory.LESSON, "same", 39 * day + 1)
        memory.add(MemoryCategory.LESSON, "old", 3)
        memory.add(MemoryCategory.FACT, "I work nights", 3) // cfg's own: never touched
        assertEquals(2, Reflection.run(memory, now = 40 * day))
        assertEquals(listOf("I work nights"), memory.all().map { it.text }.filter { it != "same" })
        assertEquals(1, memory.all().count { it.text == "same" })
    }

    @Test
    fun aReminderComesWithTheNextToolAnswerButNotWithAConfirm() = runTest {
        val settings = AssistSettingsStore(store.dataStore)
        settings.set(settings.get().copy(projectsMemory = true))
        val memory = MemoryItems()
        var home = false
        val layer = MindLayer(
            Mind(MemoryProjects(), null, { 1L }, memory), settings, now = { 1L }, memory = memory,
            intentions = Intentions(memory, { 1L }, { home }),
        )
        layer.answer(listOf(ChatMessage(ChatMessage.Role.USER, "remind me to test when I am home")))
        assertEquals("It's 11 PM.", layer.withDue("It's 11 PM."))
        home = true
        assertEquals("Text Alysia: \"hi\". Yes or no?", layer.withDue("Text Alysia: \"hi\". Yes or no?"))
        assertEquals("It's 11 PM. Also, you asked me to remind you: test.", layer.withDue("It's 11 PM."))
        assertEquals("It's 11 PM.", layer.withDue("It's 11 PM."))
    }

    @Test
    fun theWarmUpLeavesADueReminderForTheRealAnswer() = runTest {
        val settings = AssistSettingsStore(store.dataStore)
        settings.set(settings.get().copy(projectsMemory = true, smartConversation = true))
        val memory = MemoryItems()
        val layer = MindLayer(
            Mind(MemoryProjects(), null, { 1L }, memory), settings, now = { 1L }, memory = memory,
            intentions = Intentions(memory, { 1L }, { true }),
        )
        layer.answer(listOf(ChatMessage(ChatMessage.Role.USER, "remind me to test when I am home")))
        val talk = listOf(ChatMessage(ChatMessage.Role.USER, "…"))
        assertFalse(layer.system(talk, takeDue = false).last().contains("test"))
        assertTrue(layer.system(talk).last().contains("remind cfg (they asked you to): test"))
    }

    @Test
    fun theLayerRecordsCorrectionsOnlyWhenSwitchedOn() = runTest {
        val settings = AssistSettingsStore(store.dataStore)
        val memory = MemoryItems()
        val layer = MindLayer(Mind(MemoryProjects(), null, { 1L }, memory), settings, now = { 1L }, lessons = Lessons(memory) { 1L }, memory = memory)
        val talk = listOf(
            ChatMessage(ChatMessage.Role.USER, "play jellyfin"),
            ChatMessage(ChatMessage.Role.ASSISTANT, "Playing Jelly Fin."),
            ChatMessage(ChatMessage.Role.USER, "no, I said Jellyfin"),
        )
        layer.answer(talk)
        assertTrue(memory.all().isEmpty())
        settings.set(settings.get().copy(projectsMemory = true))
        layer.answer(talk)
        assertEquals(1, memory.list(MemoryCategory.LESSON).size)
    }
}
