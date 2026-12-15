package app.geeg.call

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import com.k2fsa.sherpa.onnx.OfflineTts
import com.k2fsa.sherpa.onnx.getOfflineTtsConfig
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import kotlin.coroutines.coroutineContext

/**
 * Geeg's voice: Kokoro when its files are there, else Piper, played on the call audio path so the
 * echo canceller can remove it from the microphone.
 */
class SherpaMouth(models: CallModels) : Mouth {
    private val tts: OfflineTts
    private val speakerId: Int
    private val track: AudioTrack
    private val stopped = AtomicBoolean(false)

    /** Frames written since the track was last flushed; the play head counts the same way. */
    @Volatile private var written = 0L

    init {
        val config = if (models.hasKokoro) {
            getOfflineTtsConfig(
                modelDir = models.kokoroDir.path,
                modelName = "model.onnx",
                voices = "voices.bin",
                dataDir = "${models.kokoroDir.path}/espeak-ng-data",
                numThreads = 4,
            )
        } else {
            getOfflineTtsConfig(
                modelDir = models.piperDir.path,
                modelName = "en_US-lessac-medium.onnx",
                dataDir = "${models.piperDir.path}/espeak-ng-data",
                numThreads = 2,
            )
        }
        tts = OfflineTts(config = config)
        speakerId = if (models.hasKokoro) KOKORO_AF_HEART else 0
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
            tts.generateWithCallback(text, sid = speakerId, speed = 1.05f) { samples ->
                if (stopped.get()) return@generateWithCallback 0
                track.write(samples, 0, samples.size, AudioTrack.WRITE_BLOCKING)
                written += samples.size
                1
            }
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
