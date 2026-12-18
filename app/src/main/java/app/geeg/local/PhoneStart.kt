package app.geeg.local

import java.io.File

/**
 * Where the phone model's reading of a conversation's start (its system prompt) is kept between
 * starts of the app. On the N30 (Dec 18) the first answer after opening waited about 25 s for the
 * model to read its system prompt, most of which is the same every time. The engine saves what it
 * read (llama/src/main/cpp/geeg_llama.cpp, saveStart) and, after loading the model, starts from it
 * as far as the new prompt begins the same way.
 */
object PhoneStart {
    /** Raise when llama.cpp changes (llama/src/main/cpp/CMakeLists.txt, GIT_TAG): an older reading may not fit. */
    const val FORMAT = 1

    /** The file for [model] read with [contextTokens] of room: what one model read means nothing to another. */
    fun file(dir: File, model: File, contextTokens: Int): File {
        val what = "${model.name}|${model.length()}|${model.lastModified()}|$contextTokens|$FORMAT"
        val key = java.security.MessageDigest.getInstance("SHA-256").digest(what.toByteArray())
            .take(8).joinToString("") { "%02x".format(it) }
        return File(dir, "$PREFIX$key.bin")
    }

    /** Start files in [dir] that are not [keep]: for models that are gone or were replaced. */
    fun stale(dir: File, keep: File): List<File> =
        dir.listFiles { f -> f.isFile && f.name.startsWith(PREFIX) && f != keep }?.toList().orEmpty()

    private const val PREFIX = "start-"
}
