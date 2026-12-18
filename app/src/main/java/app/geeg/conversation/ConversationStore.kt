package app.geeg.conversation

import app.geeg.providers.ChatMessage
import java.io.File
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONObject

/** Where a line of the conversation was said. TASK: the conductor's own line when a laptop job comes back. */
enum class Channel { CHAT, CALL, TASK }

/** One line of the shared conversation. [conversation] numbers the chats; "New chat" starts the next. */
data class Line(
    val id: Long,
    val conversation: Long,
    val message: ChatMessage,
    val channel: Channel,
    val atMillis: Long,
)

/**
 * The one conversation history that the text chat and the voice call share, kept on the phone only
 * as a JSON-lines file in the app's private storage. Older conversations stay in the file for memory.
 */
class ConversationStore(private val file: File, private val clock: () -> Long = System::currentTimeMillis) {
    private val lock = Any()
    private val all = mutableListOf<Line>()
    private val _current = MutableStateFlow<List<Line>>(emptyList())

    /** The lines of the current conversation, oldest first. */
    val current: StateFlow<List<Line>> = _current.asStateFlow()

    init {
        if (file.isFile) {
            file.forEachLine { raw -> runCatching { all += parse(raw) } }
        }
        publish()
    }

    private val conversationId: Long get() = all.lastOrNull()?.conversation ?: 0L

    fun add(message: ChatMessage, channel: Channel): Line = synchronized(lock) {
        val line = Line((all.lastOrNull()?.id ?: 0L) + 1, currentId ?: conversationId, message, channel, clock())
        all += line
        runCatching {
            file.parentFile?.mkdirs()
            file.appendText(format(line) + "\n")
        }
        publish()
        line
    }

    /** The highest line id, 0 when empty. */
    val lastId: Long get() = synchronized(lock) { all.lastOrNull()?.id ?: 0L }

    /**
     * A number that changes when the history is cleared and started again: the time of its first
     * line (0 while empty). The laptop drops its copy of the phone's chats when this changes.
     */
    val historyId: Long get() = synchronized(lock) { all.firstOrNull()?.atMillis ?: 0L }

    /** Up to [limit] lines with an id above [id], oldest first, every conversation (for the laptop's read-only copy). */
    fun linesAfter(id: Long, limit: Int): List<Line> = synchronized(lock) { all.asSequence().filter { it.id > id }.take(limit).toList() }

    /** Starts a new conversation; the old one stays in the file. */
    fun newConversation() = synchronized(lock) {
        currentId = conversationId + 1
        publish()
    }

    /** Set after [newConversation] until its first line is written. */
    private var currentId: Long? = null

    private fun publish() {
        val id = currentId ?: conversationId
        _current.value = all.filter { it.conversation == id }
    }

    private fun format(line: Line): String = JSONObject()
        .put("id", line.id)
        .put("c", line.conversation)
        .put("role", line.message.role.name)
        .put("text", line.message.text)
        .put("via", line.channel.name)
        .put("at", line.atMillis)
        .toString()

    private fun parse(raw: String): Line {
        val o = JSONObject(raw)
        return Line(
            id = o.getLong("id"),
            conversation = o.getLong("c"),
            message = ChatMessage(ChatMessage.Role.valueOf(o.getString("role")), o.getString("text")),
            channel = Channel.valueOf(o.getString("via")),
            atMillis = o.getLong("at"),
        )
    }
}
