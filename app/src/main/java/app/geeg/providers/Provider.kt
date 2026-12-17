package app.geeg.providers

/**
 * Where an answer can come from. The three cloud providers come first, in their fixed fallback
 * order; then the model on the phone itself and the laptop at home. [displayName] is shown to the
 * owner. Only the phone needs no key; the laptop's "key" is the token of its Geeg hub.
 */
enum class Provider(val displayName: String) {
    CLAUDE("Claude"),
    CHATGPT("ChatGPT"),
    DEEPSEEK("DeepSeek"),
    ON_PHONE("On phone"),
    LAPTOP("Laptop"),
    ;

    val needsKey: Boolean get() = this != ON_PHONE

    /** Local models get Geeg's command prompt and their answers may run a fixed command. */
    val isLocal: Boolean get() = this == ON_PHONE || this == LAPTOP

    companion object {
        val cloud: List<Provider> = listOf(CLAUDE, CHATGPT, DEEPSEEK)
    }
}
