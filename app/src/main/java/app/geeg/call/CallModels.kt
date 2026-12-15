package app.geeg.call

import java.io.File

/**
 * The speech files for a call, in `<app files>/call/`, copied there from the laptop:
 *   asr/    sherpa-onnx-streaming-zipformer-en-2023-06-26 (int8 encoder, decoder, joiner, tokens.txt)
 *   vad/    silero_vad.onnx
 *   kokoro/ kokoro-en (model.onnx, voices.bin, tokens.txt, espeak-ng-data/)   preferred voice
 *   piper/  vits-piper-en_US-lessac-medium (en_US-lessac-medium.onnx, tokens.txt, espeak-ng-data/)  fallback
 */
class CallModels(val root: File) {
    val asrDir = File(root, "asr")
    val asrEncoder = File(asrDir, "encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx")
    val asrDecoder = File(asrDir, "decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx")
    val asrJoiner = File(asrDir, "joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx")
    val asrTokens = File(asrDir, "tokens.txt")
    val vad = File(root, "vad/silero_vad.onnx")
    val kokoroDir = File(root, "kokoro")
    val piperDir = File(root, "piper")

    init {
        listOf(asrDir, vad.parentFile!!, kokoroDir, piperDir).forEach { it.mkdirs() }
    }

    val hasEars: Boolean get() = listOf(asrEncoder, asrDecoder, asrJoiner, asrTokens, vad).all { it.isFile }
    val hasKokoro: Boolean get() = File(kokoroDir, "model.onnx").isFile && File(kokoroDir, "voices.bin").isFile
    val hasPiper: Boolean get() = File(piperDir, "en_US-lessac-medium.onnx").isFile

    /** What is missing, in plain words, or null when a call can start. */
    fun missing(): String? = when {
        !hasEars -> "The speech recognition files are not on the phone yet."
        !hasKokoro && !hasPiper -> "The voice files are not on the phone yet."
        else -> null
    }
}
