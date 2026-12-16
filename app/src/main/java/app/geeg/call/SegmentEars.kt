package app.geeg.call

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import com.k2fsa.sherpa.onnx.OfflineModelConfig
import com.k2fsa.sherpa.onnx.OfflineMoonshineModelConfig
import com.k2fsa.sherpa.onnx.OfflineRecognizer
import com.k2fsa.sherpa.onnx.OfflineRecognizerConfig
import com.k2fsa.sherpa.onnx.OfflineTransducerModelConfig
import com.k2fsa.sherpa.onnx.SileroVadModelConfig
import com.k2fsa.sherpa.onnx.Vad
import com.k2fsa.sherpa.onnx.VadModelConfig
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Hears cfg the accurate way: Silero VAD cuts the microphone into utterances, and each whole
 * utterance goes to an offline recogniser (Parakeet or Moonshine), which is far better at real
 * speech than the small streaming model. While cfg is still talking, the words so far are
 * recognised every [PARTIAL_EVERY] samples so the call can show them and tell a real barge-in
 * from noise or echo.
 */
class SegmentEars(private val models: CallModels) : Ears {

    @SuppressLint("MissingPermission")
    override fun hear(): Flow<Heard> = callbackFlow {
        val started = System.nanoTime()
        val recognizer = OfflineRecognizer(config = OfflineRecognizerConfig(modelConfig = modelConfig()))
        CallLog.info("ears: ${models.hearing} ready after ${CallLog.since(started)} ms")
        val vad = Vad(
            config = VadModelConfig(
                sileroVadModelConfig = SileroVadModelConfig(
                    model = models.vad.path,
                    threshold = 0.5f,
                    // A turn ends after this much silence; short pauses inside a sentence are kept.
                    minSilenceDuration = 0.7f,
                    minSpeechDuration = 0.25f,
                    windowSize = VAD_WINDOW,
                    maxSpeechDuration = 20f,
                ),
                sampleRate = SAMPLE_RATE,
                numThreads = 1,
            ),
        )
        val bufferSize = maxOf(
            AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT),
            // Room for 10 s, so audio is never dropped while an utterance is being recognised.
            SAMPLE_RATE * 2 * 10,
        )
        // VOICE_COMMUNICATION keeps the phone's echo canceller on, needed on the loudspeaker. The
        // noise suppressor is left off: it smears consonants and the recogniser does better without.
        val record = AudioRecord(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            bufferSize,
        )
        val echo = if (AcousticEchoCanceler.isAvailable()) AcousticEchoCanceler.create(record.audioSessionId) else null
        echo?.enabled = true

        val job = launch(Dispatchers.Default) {
            val pcm = ShortArray(CHUNK)
            val window = FloatArray(VAD_WINDOW)
            var fill = 0
            var talking = false
            val utterance = SampleBuffer()
            val preRoll = SampleBuffer()
            var nextPartialAt = PARTIAL_EVERY
            var lastPartial = ""
            record.startRecording()
            while (isActive) {
                val n = record.read(pcm, 0, pcm.size)
                if (n <= 0) continue
                for (i in 0 until n) {
                    val sample = pcm[i] / 32768f
                    window[fill++] = sample
                    if (fill < VAD_WINDOW) continue
                    fill = 0
                    vad.acceptWaveform(window.copyOf())
                    val now = vad.isSpeechDetected()
                    if (now && !talking) {
                        trySend(Heard.SpeechStarted)
                        utterance.clear()
                        utterance.add(preRoll)
                        nextPartialAt = utterance.size + PARTIAL_EVERY
                        lastPartial = ""
                    }
                    talking = now
                    if (talking) utterance.add(window) else preRoll.addKeepingLast(window, PRE_ROLL)
                    while (!vad.empty()) {
                        val segment = vad.front().samples
                        vad.pop()
                        // The VAD's own segment is the whole utterance; ours adds the pre-roll.
                        val audio = if (utterance.size > segment.size) utterance.toArray() else segment
                        utterance.clear()
                        val text = recognise(recognizer, audio)
                        CallLog.info("heard (${audio.size * 1000L / SAMPLE_RATE} ms): \"$text\"")
                        if (text.isNotEmpty()) trySend(Heard.Final(text))
                    }
                    if (talking && utterance.size >= nextPartialAt && utterance.size <= MAX_PARTIAL) {
                        nextPartialAt = utterance.size + PARTIAL_EVERY
                        val text = recognise(recognizer, utterance.toArray())
                        if (text.isNotEmpty() && text != lastPartial) {
                            lastPartial = text
                            trySend(Heard.Partial(text))
                        }
                    }
                }
            }
        }
        awaitClose {
            job.cancel()
            runCatching { record.stop() }
            record.release()
            echo?.release()
            vad.release()
            recognizer.release()
        }
    }.flowOn(Dispatchers.Default)

    private fun recognise(recognizer: OfflineRecognizer, audio: FloatArray): String {
        val start = System.nanoTime()
        val stream = recognizer.createStream()
        try {
            stream.acceptWaveform(Gain.normalise(audio), SAMPLE_RATE)
            recognizer.decode(stream)
            return CallWords.tidy(CallWords.fixName(recognizer.getResult(stream).text.trim())).also {
                CallLog.info("recognised ${audio.size * 1000L / SAMPLE_RATE} ms of speech in ${CallLog.since(start)} ms")
            }
        } finally {
            stream.release()
        }
    }

    private fun modelConfig(): OfflineModelConfig = when (models.hearing) {
        CallModels.Hearing.MOONSHINE -> {
            val dir = models.moonshineDir
            OfflineModelConfig(
                moonshine = OfflineMoonshineModelConfig(
                    preprocessor = File(dir, "preprocess.onnx").path,
                    encoder = File(dir, "encode.int8.onnx").path,
                    uncachedDecoder = File(dir, "uncached_decode.int8.onnx").path,
                    cachedDecoder = File(dir, "cached_decode.int8.onnx").path,
                ),
                tokens = File(dir, "tokens.txt").path,
                numThreads = THREADS,
            )
        }
        else -> {
            val dir = models.parakeetDir
            OfflineModelConfig(
                transducer = OfflineTransducerModelConfig(
                    encoder = File(dir, "encoder.int8.onnx").path,
                    decoder = File(dir, "decoder.int8.onnx").path,
                    joiner = File(dir, "joiner.int8.onnx").path,
                ),
                tokens = File(dir, "tokens.txt").path,
                modelType = "nemo_transducer",
                numThreads = THREADS,
            )
        }
    }

    private companion object {
        const val SAMPLE_RATE = 16_000
        const val CHUNK = 1_600 // 100 ms
        const val VAD_WINDOW = 512
        const val THREADS = 4
        const val PRE_ROLL = SAMPLE_RATE * 3 / 10 // 0.3 s before the VAD fires, so first sounds aren't cut
        const val PARTIAL_EVERY = SAMPLE_RATE * 8 / 10 // words so far, every 0.8 s of talking
        const val MAX_PARTIAL = SAMPLE_RATE * 6 // longer than this, wait for the end of the turn
    }
}

/** A growable float buffer for audio. */
internal class SampleBuffer {
    private var data = FloatArray(SAMPLE_START)
    var size = 0
        private set

    fun add(samples: FloatArray) {
        ensure(size + samples.size)
        samples.copyInto(data, size)
        size += samples.size
    }

    fun add(other: SampleBuffer) {
        ensure(size + other.size)
        other.data.copyInto(data, size, 0, other.size)
        size += other.size
    }

    /** Adds [samples] and drops the oldest so at most [keep] remain. */
    fun addKeepingLast(samples: FloatArray, keep: Int) {
        add(samples)
        if (size > keep) {
            data.copyInto(data, 0, size - keep, size)
            size = keep
        }
    }

    fun clear() {
        size = 0
    }

    fun toArray(): FloatArray = data.copyOf(size)

    private fun ensure(capacity: Int) {
        if (capacity > data.size) data = data.copyOf(maxOf(capacity, data.size * 2))
    }

    private companion object {
        const val SAMPLE_START = 16_000
    }
}

/** Brings quiet speech up to a level the recogniser likes, without clipping loud speech. */
internal object Gain {
    private const val TARGET_PEAK = 0.5f
    private const val MAX_GAIN = 8f

    fun normalise(audio: FloatArray): FloatArray {
        var peak = 0f
        for (s in audio) peak = maxOf(peak, kotlin.math.abs(s))
        if (peak <= 0f || peak >= TARGET_PEAK) return audio
        val gain = minOf(TARGET_PEAK / peak, MAX_GAIN)
        return FloatArray(audio.size) { audio[it] * gain }
    }
}
