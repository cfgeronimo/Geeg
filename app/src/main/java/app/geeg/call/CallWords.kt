package app.geeg.call

/** Lower-case words of a spoken line, letters and digits only, for comparing what was heard. */
object CallWords {
    private val word = Regex("[\\p{L}\\p{N}']+")

    fun of(text: String): List<String> = word.findAll(text.lowercase()).map { it.value.trim('\'') }
        .filter { it.isNotEmpty() }.toList()
}
