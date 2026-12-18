package app.geeg.dot

/**
 * Which model service does the larger jobs, as cfg changes it by saying so ("next brain", "next model", "use
 * Gemini as your brain", "which brain are you using"). Each answer is what Geegee says back; null
 * means it is not this one's to answer and the turn goes on as ever.
 */
interface BrainSwap {
    /** Moves on to the next service that is ready, round and round, with "automatic" as one stop. */
    suspend fun next(): String?

    /** Moves on to the next model of the service in use. */
    suspend fun nextModel(): String?

    /** Switches to the service [name] names; null when it names none. */
    suspend fun use(name: String): String?

    /** Which one is in use. */
    suspend fun which(): String?
}
