package app.geeg.commands

/** Geeg's fixed commands. [id] is what the model writes after CMD and what the laptop hub runs. */
enum class CommandName(val id: String, val takesText: Boolean = false) {
    SPOTIFY_PLAY("spotify.play", takesText = true),
    MOVIE_PLAY("movie.play", takesText = true),
    MOVIE_PAUSE("movie.pause"),
    MOVIE_RESUME("movie.resume"),
    MOVIE_STOP("movie.stop"),
    MOVIE_SKIP("movie.skip"),
    MOVIE_BACK("movie.back"),
    MOVIE_RESTART("movie.restart"),
    MOVIE_MUTE("movie.mute"),
    MOVIE_RANDOM("movie.random"),
    MOVIE_NEXT("movie.next"),
    MOVIE_VOLUME("movie.volume", takesText = true),
}

/** One command to run. [arg] is the song, film title or volume; null for commands without one. */
data class Command(val name: CommandName, val arg: String?) {

    /** What Geeg says when the command ran. */
    fun doneMessage(): String = when (name) {
        CommandName.SPOTIFY_PLAY -> "Playing “$arg” on Spotify."
        CommandName.MOVIE_PLAY -> "Playing “$arg” on the TV."
        CommandName.MOVIE_PAUSE -> "Paused the film."
        CommandName.MOVIE_RESUME -> "Resumed the film."
        CommandName.MOVIE_STOP -> "Stopped the film."
        CommandName.MOVIE_SKIP -> "Skipped ahead."
        CommandName.MOVIE_BACK -> "Went back."
        CommandName.MOVIE_RESTART -> "Restarted the film."
        CommandName.MOVIE_MUTE -> "Muted the TV."
        CommandName.MOVIE_RANDOM -> "Playing a random film."
        CommandName.MOVIE_NEXT -> "Playing the next one."
        CommandName.MOVIE_VOLUME -> "Volume set to $arg."
    }
}

/**
 * Reads a model's answer for a `CMD <name> [text]` line. Anything that is not exactly one of the
 * fixed commands with a sensible argument is not a command, and the answer is shown as text.
 */
object CommandParser {
    private val line = Regex("""^[\s`*>-]*CMD\s+([a-z]+\.[a-z]+)\s*(.*?)[\s`*.]*$""")
    private const val MAX_ARG_CHARS = 200

    fun parse(answer: String): Command? {
        val first = answer.lineSequence().map { it.trim() }.firstOrNull { it.isNotEmpty() } ?: return null
        val match = line.matchEntire(first) ?: return null
        val name = CommandName.entries.firstOrNull { it.id == match.groupValues[1] } ?: return null
        val arg = match.groupValues[2].trim().trim('"', '“', '”', '\'').trim()
        if (!name.takesText) return Command(name, null)
        if (arg.isEmpty() || arg.length > MAX_ARG_CHARS || arg.any { it.isISOControl() }) return null
        if (name == CommandName.MOVIE_VOLUME) {
            val level = arg.removeSuffix("%").trim().toIntOrNull() ?: return null
            if (level !in 0..100) return null
            return Command(name, level.toString())
        }
        return Command(name, arg)
    }
}
