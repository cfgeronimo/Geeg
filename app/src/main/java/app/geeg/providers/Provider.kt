package app.geeg.providers

/** The three providers, in the fixed fallback order. [displayName] is the name shown to the owner. */
enum class Provider(val displayName: String) {
    CLAUDE("Claude"),
    CHATGPT("ChatGPT"),
    DEEPSEEK("DeepSeek"),
}
