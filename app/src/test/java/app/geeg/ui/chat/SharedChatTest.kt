package app.geeg.ui.chat

import app.geeg.conversation.Channel
import app.geeg.conversation.ConversationStore
import app.geeg.providers.AnswerStream
import app.geeg.providers.ChatMessage
import app.geeg.providers.ChatMessage.Role
import app.geeg.providers.Provider
import app.geeg.router.RouteResult
import java.io.File
import kotlin.coroutines.coroutineContext
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** Phase 12a: streamed answers, and one history shared by the chat and the voice call. */
@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
class SharedChatTest {
    @get:Rule val folder = TemporaryFolder()

    private lateinit var file: File

    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
        file = File(folder.root, "conversation.jsonl")
    }

    @After
    fun tearDown() = Dispatchers.resetMain()

    private fun answered(text: String) = RouteResult.Answered(text, Provider.ON_PHONE, "qwen", emptyList())

    @Test
    fun theAnswerShowsWordByWordWhileItIsWritten() {
        val release = CompletableDeferred<Unit>()
        val vm = ChatViewModel({ _, _ ->
            val stream = coroutineContext[AnswerStream]!!
            stream.onText("Paris is ")
            stream.onText("the capital.")
            release.await()
            answered("Paris is the capital.")
        }, flowOf(0L))

        vm.send("capital of France?")
        assertEquals("Paris is the capital.", vm.state.value.streaming)
        assertTrue(vm.state.value.sending)

        release.complete(Unit)
        assertEquals("", vm.state.value.streaming)
        assertEquals("Paris is the capital.", (vm.state.value.items.last() as ChatItem.Answer).text)
    }

    @Test
    fun aCommandLineIsNeverStreamedOntoTheScreen() {
        val release = CompletableDeferred<Unit>()
        val vm = ChatViewModel({ _, _ ->
            coroutineContext[AnswerStream]!!.onText("CMD spotify.play Hey Jude")
            release.await()
            answered("Playing Hey Jude.")
        }, flowOf(0L))
        vm.send("play hey jude")
        assertEquals("", vm.state.value.streaming)
        release.complete(Unit)
    }

    @Test
    fun chatAndCallShareOneHistoryThatSurvivesARestart() {
        val store = ConversationStore(file)
        val vm = ChatViewModel({ _, _ -> answered("Hi cfg.") }, flowOf(0L), store)
        vm.send("hello")
        // A voice call adds its turns to the same history...
        store.add(ChatMessage(Role.USER, "what's on tonight"), Channel.CALL)
        store.add(ChatMessage(Role.ASSISTANT, "Alien is on at nine."), Channel.CALL)

        val texts = vm.state.value.items.map {
            when (it) {
                is ChatItem.User -> it.text
                is ChatItem.Answer -> it.text
                else -> "?"
            }
        }
        assertEquals(listOf("hello", "Hi cfg.", "what's on tonight", "Alien is on at nine."), texts)

        // ...and the whole conversation is back after the app restarts.
        val reopened = ConversationStore(file)
        assertEquals(4, reopened.current.value.size)
        val vm2 = ChatViewModel({ _, _ -> answered("x") }, flowOf(0L), reopened)
        assertEquals(4, vm2.state.value.items.size)
    }

    @Test
    fun newChatStartsAFreshConversationButKeepsTheOldOneOnFile() {
        val store = ConversationStore(file)
        val vm = ChatViewModel({ _, _ -> answered("ok") }, flowOf(0L), store)
        vm.send("first")
        vm.newChat()
        assertEquals(0, store.current.value.size)
        vm.send("second")
        assertEquals(listOf("second", "ok"), store.current.value.map { it.message.text })
        assertEquals(4, file.readLines().size)
    }

    @Test
    fun opensWithWhereWasIOnAnOlderConversation() {
        var clock = 1_000_000L
        val store = ConversationStore(file) { clock }
        store.add(ChatMessage(Role.USER, "plan my trip to Tokyo"), Channel.CHAT)
        store.add(ChatMessage(Role.ASSISTANT, "Sure, when?"), Channel.CHAT)

        clock += ChatViewModel.RESUME_AFTER_MILLIS + 1
        val vm = ChatViewModel({ _, _ -> answered("ok") }, flowOf(0L), ConversationStore(file) { clock }, now = { clock })
        assertEquals("plan my trip to Tokyo", vm.state.value.resume)
        vm.carryOn()
        assertEquals(null, vm.state.value.resume)
        assertEquals(2, vm.state.value.items.size)

        val again = ChatViewModel({ _, _ -> answered("ok") }, flowOf(0L), ConversationStore(file) { clock }, now = { clock })
        again.somethingElse()
        assertEquals(null, again.state.value.resume)
        assertTrue(again.state.value.items.isEmpty())
    }

    @Test
    fun noWhereWasIForARecentConversation() {
        val store = ConversationStore(file) { 5_000L }
        store.add(ChatMessage(Role.USER, "hi"), Channel.CHAT)
        val vm = ChatViewModel({ _, _ -> answered("ok") }, flowOf(0L), ConversationStore(file) { 5_000L }, now = { 6_000L })
        assertEquals(null, vm.state.value.resume)
    }
}
