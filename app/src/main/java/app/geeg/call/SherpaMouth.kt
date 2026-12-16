package app.geeg.call

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import com.k2fsa.sherpa.onnx.OfflineTts
import com.k2fsa.sherpa.onnx.OfflineTtsConfig
import com.k2fsa.sherpa.onnx.OfflineTtsKokoroModelConfig
import com.k2fsa.sherpa.onnx.OfflineTtsModelConfig
import com.k2fsa.sherpa.onnx.OfflineTtsVitsModelConfig
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import kotlin.coroutines.coroutineContext

/**
 * Geeg's voice: Piper (fast) or, when cfg picks it, Kokoro (nicer, slower), played on the call
 * audio path so the echo canceller can remove it from the microphone.
 */
class SherpaMouth(models: CallModels, wantKokoro: Boolean = false) : Mouth {
    private val kokoro = models.useKokoro(wantKokoro)
    private val tts: OfflineTts
    private val speakerId: Int
    private val track: AudioTrack
    private val stopped = AtomicBoolean(false)

    /** Frames written since the track was last flushed; the play head counts the same way. */
    @Volatile private var written = 0L

    init {
        // sherpa-onnx 1.13.8's getOfflineTtsConfig has no defaults, so the configs are built directly.
        val modelConfig = if (kokoro) {
            val dir = models.kokoroDir
            // The multi-language Kokoro 1.0 reads English words from its US lexicon when it has one.
            val lexicon = File(dir, "lexicon-us-en.txt").takeIf { it.isFile }?.path ?: ""
            OfflineTtsModelConfig(
                kokoro = OfflineTtsKokoroModelConfig(
                    model = File(dir, "model.onnx").path,
                    voices = File(dir, "voices.bin").path,
                    tokens = File(dir, "tokens.txt").path,
                    dataDir = File(dir, "espeak-ng-data").path,
                    lexicon = lexicon,
                    lang = "en-us",
                ),
                numThreads = 4,
            )
        } else {
            val dir = models.piperDir
            OfflineTtsModelConfig(
                vits = OfflineTtsVitsModelConfig(
                    model = File(dir, "en_US-lessac-medium.onnx").path,
                    tokens = File(dir, "tokens.txt").path,
                    dataDir = File(dir, "espeak-ng-data").path,
                ),
                numThreads = 2,
            )
        }
        val config = OfflineTtsConfig(model = modelConfig)
        tts = OfflineTts(config = config)
        speakerId = if (kokoro) KOKORO_AF_HEART else 0
        CallLog.info("voice: ${if (kokoro) "kokoro" else "piper"}, ${tts.sampleRate()} Hz")
        val rate = tts.sampleRate()
        track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build(),
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_FLOAT)
                    .setSampleRate(rate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build(),
            )
            .setTransferMode(AudioTrack.MODE_STREAM)
            .setBufferSizeInBytes(AudioTrack.getMinBufferSize(rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_FLOAT) * 2)
            .build()
    }

    override suspend fun say(text: String) {
        stopped.set(false)
        withContext(Dispatchers.Default) {
            track.play()
            val start = System.nanoTime()
            var first = true
            val onSamples = nativeSamplesCallback { samples ->
                if (stopped.get()) {
                    0
                } else {
                    if (first) {
                        first = false
                        CallLog.info("voice: first audio after ${CallLog.since(start)} ms for ${text.length} chars")
                    }
                    track.write(samples, 0, samples.size, AudioTrack.WRITE_BLOCKING)
                    written += samples.size
                    1
                }
            }
            tts.generateWithCallback(text, sid = speakerId, speed = 1.05f, callback = onSamples)
            // Wait until the written audio has actually been played.
            while (coroutineContext.isActive && !stopped.get() && (track.playbackHeadPosition.toLong() and 0xFFFFFFFFL) < written) delay(20)
        }
    }

    override fun stop() {
        stopped.set(true)
        runCatching {
            track.pause()
            track.flush()
        }
        written = 0
    }

    fun release() {
        stop()
        track.release()
        tts.release()
    }

    private companion object {
        /** Kokoro's "af_heart", a warm American female voice; the laptop check confirms the id. */
        const val KOKORO_AF_HEART = 3
    }
}

/**
 * Wraps [block] for sherpa-onnx's generateWithCallback. Its native code looks up
 * invoke([F)Ljava/lang/Integer; on the callback object. Kotlin 2 compiles plain lambdas through
 * invokedynamic without that method, so the first spoken word crashed the app (JNI
 * NoSuchMethodError, SIGABRT). A serializable lambda is compiled as a class that has it.
 */
internal fun nativeSamplesCallback(block: (FloatArray) -> Int): (FloatArray) -> Int =
    @JvmSerializableLambda { samples: FloatArray -> block(samples) }
