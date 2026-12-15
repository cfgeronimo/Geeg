package app.geeg.call

import java.io.File

/**
 * The speech files for a call, in `<app files>/call/`, copied there from the laptop:
 *   parakeet/  sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8 (encoder/decoder/joiner.int8.onnx, tokens.txt)  best hearing
 *   moonshine/ sherpa-onnx-moonshine-base-en-int8 (preprocess, encode, uncached_decode, cached_decode, tokens.txt)
 *   asr/    sherpa-onnx-streaming-zipformer-en-2023-06-26 (int8 encoder, decoder, joiner, tokens.txt)  first version
 *   vad/    silero_vad.onnx
 *   kokoro/ kokoro-multi-lang-v1_0 int8 (model.onnx, voices.bin, tokens.txt, lexicon-us-en.txt, espeak-ng-data/)
 *   piper/  vits-piper-en_US-lessac-medium (en_US-lessac-medium.onnx, tokens.txt, espeak-ng-data/)  default voice
 */
class CallModels(val root: File) {
    val asrDir = File(root, "asr")
    val asrEncoder = File(asrDir, "encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx")
    val asrDecoder = File(asrDir, "decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx")
    val asrJoiner = File(asrDir, "joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx")
    val asrTokens = File(asrDir, "tokens.txt")
    val vad = File(root, "vad/silero_vad.onnx")
    val parakeetDir = File(root, "parakeet")
    val moonshineDir = File(root, "moonshine")
    val kokoroDir = File(root, "kokoro")
    val piperDir = File(root, "piper")

    init {
        listOf(asrDir, vad.parentFile!!, parakeetDir, moonshineDir, kokoroDir, piperDir).forEach { it.mkdirs() }
    }

    val hasStreamingAsr: Boolean get() = listOf(asrEncoder, asrDecoder, asrJoiner, asrTokens).all { it.isFile }
    val hasParakeet: Boolean get() =
        listOf("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt").all { File(parakeetDir, it).isFile }
    val hasMoonshine: Boolean get() = MOONSHINE_FILES.all { File(moonshineDir, it).isFile }

    /** Which recogniser a call uses: the most accurate one that is on the phone. */
    val hearing: Hearing?
        get() = when {
            !vad.isFile -> null
            hasParakeet -> Hearing.PARAKEET
            hasMoonshine -> Hearing.MOONSHINE
            hasStreamingAsr -> Hearing.STREAMING_ZIPFORMER
            else -> null
        }

    val hasEars: Boolean get() = hearing != null
    val hasKokoro: Boolean get() = File(kokoroDir, "model.onnx").isFile && File(kokoroDir, "voices.bin").isFile
    val hasPiper: Boolean get() = File(piperDir, "en_US-lessac-medium.onnx").isFile

    /** Piper unless cfg picked Kokoro and its files are there. */
    fun useKokoro(wanted: Boolean): Boolean = wanted && hasKokoro || !hasPiper && hasKokoro

    /** What is missing, in plain words, or null when a call can start. */
    fun missing(): String? = when {
        !hasEars -> "The speech recognition files are not on the phone yet."
        !hasKokoro && !hasPiper -> "The voice files are not on the phone yet."
        else -> null
    }

    enum class Hearing { PARAKEET, MOONSHINE, STREAMING_ZIPFORMER }

    companion object {
        val MOONSHINE_FILES = listOf(
            "preprocess.onnx", "encode.int8.onnx", "uncached_decode.int8.onnx", "cached_decode.int8.onnx", "tokens.txt",
        )
    }
}
