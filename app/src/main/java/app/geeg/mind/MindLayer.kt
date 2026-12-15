package app.geeg.mind

import app.geeg.assist.AssistSettingsStore
import app.geeg.local.LOCAL_SYSTEM_PROMPT
import app.geeg.providers.ChatMessage

/**
 * Puts [Mind] in front of the chat and the call, behind two Settings switches (both off by default):
 * "Projects and memory" lets code answer project requests; "Smart conversation" swaps in [Persona]
 * and adds a short context message. The first system message stays fixed so the phone's prompt
 * cache keeps working; the context goes in a second one.
 */
class MindLayer(private val mind: Mind, private val switches: AssistSettingsStore) {

    /** Code's reply to a project request, or null to let the tools and the model answer. */
    suspend fun answer(conversation: List<ChatMessage>): String? {
        val latest = conversation.lastOrNull()?.takeIf { it.role == ChatMessage.Role.USER }?.text ?: return null
        if (!switches.get().projectsMemory) return null
        return synchronized(mind) { mind.handle(latest) }
    }

    /** The system messages for the phone model: [extraRules] are added after the base prompt. */
    suspend fun system(conversation: List<ChatMessage>, extraRules: String = ""): List<String> {
        val s = switches.get()
        val base = (if (s.smartConversation) Persona.PROMPT else LOCAL_SYSTEM_PROMPT) +
            (if (extraRules.isEmpty()) "" else "\n$extraRules")
        if (!s.smartConversation) return listOf(base)
        val context = synchronized(mind) { mind.context(conversation) } ?: return listOf(base)
        return listOf(base, "Keep in mind (don't read this out):\n$context")
    }
}
