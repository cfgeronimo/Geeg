package app.geeg.providers

/** One turn of the conversation as it is sent to a provider. */
data class ChatMessage(val role: Role, val text: String) {
    enum class Role { USER, ASSISTANT }
}
