package app.geeg.router

import app.geeg.providers.ChatMessage
import app.geeg.providers.ChatMessage.Role
import app.geeg.providers.Provider
import org.junit.Assert.assertEquals
import org.junit.Test

class TaskClassifierTest {

    private val paste = "Lorem ipsum dolor sit amet. ".repeat(100)
    private val hugePaste = "Lorem ipsum dolor sit amet. ".repeat(250)

    @Test
    fun planningWritingAndCodeGoToClaude() {
        val messages = listOf(
            "Plan my week around the dentist on Tuesday",
            "Make a roadmap for the garden shed",
            "What are the next milestones for the project?",
            "Draft a reply to my landlord",
            "Write an email to the school about Friday",
            "Help me with an essay on tulips",
            "Can you edit this paragraph: it were a dark night",
            "Why does this function return null?",
            "There is a bug in my loop",
            "Refactor this to use a map",
            "REFACTORING ideas please",
            "```\nval x = 1\n```",
            "I get this exception when I start the app",
        )

        for (message in messages) {
            assertEquals(message, TaskKind.PLANNING_WRITING_CODE, classify(message))
        }
    }

    @Test
    fun shortQuestionsAndGenerationGoToChatGpt() {
        val messages = listOf(
            "What is the capital of Peru?",
            "Give me ten names for a cat",
            "Ideas for dinner tonight",
            "List the planets",
            "How tall is a giraffe?",
            "Tell me about the planet Mars",
            "Is an editor the same as a publisher?",
            "Summarise the plot of Hamlet",
            "",
        )

        for (message in messages) {
            assertEquals(message, TaskKind.QUICK_GENERATION, classify(message))
        }
    }

    @Test
    fun readingWordsWithALongPasteGoToDeepSeek() {
        val messages = listOf(
            "Summarise this:\n$paste",
            "Summarize this:\n$paste",
            "Extract the dates from this text:\n$paste",
            "Read this and tell me who wrote it:\n$paste",
            "TL;DR please\n$paste",
        )

        for (message in messages) {
            assertEquals(message.take(40), TaskKind.BULK_READING, classify(message))
        }
    }

    @Test
    fun aVeryLongMessageIsBulkReadingWhateverItSays() {
        assertEquals(TaskKind.BULK_READING, classify(hugePaste))
        assertEquals(TaskKind.BULK_READING, classify("Fix the bug in this code:\n$hugePaste"))
    }

    @Test
    fun theVeryLongLimitIsExclusive() {
        assertEquals(TaskKind.QUICK_GENERATION, classify("a".repeat(TaskClassifier.VERY_LONG_CHARS)))
        assertEquals(TaskKind.BULK_READING, classify("a".repeat(TaskClassifier.VERY_LONG_CHARS + 1)))
    }

    @Test
    fun aLongPasteWithoutAReadingWordIsNotBulkReading() {
        assertEquals(TaskKind.QUICK_GENERATION, classify("What language is this?\n$paste"))
        assertEquals(TaskKind.PLANNING_WRITING_CODE, classify("Rewrite this to sound friendlier:\n$paste"))
    }

    @Test
    fun aReadingWordAfterAVeryLongConversationIsBulkReading() {
        val conversation = listOf(
            ChatMessage(Role.USER, hugePaste),
            ChatMessage(Role.ASSISTANT, "Got it."),
            ChatMessage(Role.USER, "Now summarise that"),
        )

        assertEquals(TaskKind.BULK_READING, TaskClassifier.classify(conversation))
    }

    @Test
    fun onlyTheLatestUserMessageDecidesTheWords() {
        val conversation = listOf(
            ChatMessage(Role.USER, "Write an email to my boss"),
            ChatMessage(Role.ASSISTANT, "Here is a draft of the email."),
            ChatMessage(Role.USER, "Thanks. How tall is a giraffe?"),
        )

        assertEquals(TaskKind.QUICK_GENERATION, TaskClassifier.classify(conversation))
    }

    @Test
    fun anEmptyConversationIsQuickGeneration() {
        assertEquals(TaskKind.QUICK_GENERATION, TaskClassifier.classify(emptyList()))
    }

    @Test
    fun eachKindHasItsFirstProvider() {
        assertEquals(Provider.CLAUDE, TaskKind.PLANNING_WRITING_CODE.firstChoice)
        assertEquals(Provider.CHATGPT, TaskKind.QUICK_GENERATION.firstChoice)
        assertEquals(Provider.DEEPSEEK, TaskKind.BULK_READING.firstChoice)
    }

    private fun classify(message: String): TaskKind =
        TaskClassifier.classify(listOf(ChatMessage(Role.USER, message)))
}
