package app.geeg.router

import app.geeg.providers.Provider

/** The kind of work a message asks for. [firstChoice] is the provider tried first for it. */
enum class TaskKind(val firstChoice: Provider) {
    PLANNING_WRITING_CODE(Provider.CLAUDE),
    QUICK_GENERATION(Provider.CHATGPT),
    BULK_READING(Provider.DEEPSEEK),
}
