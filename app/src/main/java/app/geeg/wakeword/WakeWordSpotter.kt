package app.geeg.wakeword

import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.KeywordSpotter
import com.k2fsa.sherpa.onnx.KeywordSpotterConfig
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineStream
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig

/** Listens for [WakeWord.KEYWORDS] in 16 kHz audio with sherpa-onnx's keyword spotter. */
class WakeWordSpotter(files: WakeWordFiles, keywords: String = WakeWord.KEYWORDS) : AutoCloseable {
    init {
        files.writeKeywords(keywords)
    }

    private val spotter = KeywordSpotter(
        config = KeywordSpotterConfig(
            featConfig = FeatureConfig(sampleRate = 16_000, featureDim = 80),
            modelConfig = OnlineModelConfig(
                transducer = OnlineTransducerModelConfig(
                    encoder = files.encoder.path,
                    decoder = files.decoder.path,
                    joiner = files.joiner.path,
                ),
                tokens = files.tokens.path,
                numThreads = 1,
            ),
            keywordsFile = files.keywords.path,
        ),
    )
    private val stream: OnlineStream = spotter.createStream(keywords)

    /** Feeds [samples] (floats in -1..1); returns the keyword when it was just said, else null. */
    fun accept(samples: FloatArray): String? {
        stream.acceptWaveform(samples, 16_000)
        var found: String? = null
        while (spotter.isReady(stream)) {
            spotter.decode(stream)
            val keyword = spotter.getResult(stream).keyword
            if (keyword.isNotBlank()) {
                found = keyword
                spotter.reset(stream)
            }
        }
        return found
    }

    override fun close() {
        stream.release()
        spotter.release()
    }
}
