package app.geeg.commands

import app.geeg.providers.ChatMessage
import app.geeg.providers.Provider
import app.geeg.router.ModelRouter
import app.geeg.router.RouteResult

/**
 * The router the chat uses: the model router, then, when a local model answered with a CMD line,
 * the matching fixed command. The command's outcome replaces the CMD line in the chat.
 */
class CommandingRouter(
    private val models: ModelRouter,
    private val commands: CommandRunner,
) {
    suspend fun send(conversation: List<ChatMessage>, pick: Provider? = null): RouteResult {
        val result = models.send(conversation, pick)
        if (result !is RouteResult.Answered || !result.provider.isLocal) return result
        val command = CommandParser.parse(result.text) ?: return result
        return result.copy(text = commands.run(command).message)
    }
}
