package app.geeg.call

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import com.k2fsa.sherpa.onnx.EndpointConfig
import com.k2fsa.sherpa.onnx.EndpointRule
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineRecognizer
import com.k2fsa.sherpa.onnx.OnlineRecognizerConfig
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig
import com.k2fsa.sherpa.onnx.SileroVadModelConfig
import com.k2fsa.sherpa.onnx.Vad
import com.k2fsa.sherpa.onnx.VadModelConfig
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * The microphone through the phone's call audio path (echo cancellation on), into Silero VAD for
 * "cfg started talking" and a streaming Zipformer for the words. RECORD_AUDIO must be granted.
 */
class SherpaEars(private val models: CallModels) : Ears {

    @SuppressLint("MissingPermission")
    override fun hear(): Flow<Heard> = callbackFlow {
        val recognizer = OnlineRecognizer(
            config = OnlineRecognizerConfig(
                modelConfig = OnlineModelConfig(
                    transducer = OnlineTransducerModelConfig(
                        encoder = models.asrEncoder.path,
                        decoder = models.asrDecoder.path,
                        joiner = models.asrJoiner.path,
                    ),
                    tokens = models.asrTokens.path,
                    modelType = "zipformer2",
                    numThreads = 2,
                ),
                // A turn ends after 0.8 s of silence once something was said.
                endpointConfig = EndpointConfig(
                    rule1 = EndpointRule(false, 2.4f, 0.0f),
                    rule2 = EndpointRule(true, 0.8f, 0.0f),
                    rule3 = EndpointRule(false, 0.0f, 20.0f),
                ),
            ),
        )
        val vad = Vad(
            config = VadModelConfig(
                sileroVadModelConfig = SileroVadModelConfig(
                    model = models.vad.path,
                    threshold = 0.6f,
                    minSilenceDuration = 0.3f,
                    minSpeechDuration = 0.25f,
                ),
                sampleRate = SAMPLE_RATE,
            ),
        )
        val bufferSize = maxOf(
            AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT),
            CHUNK * 2 * 4,
        )
        val record = AudioRecord(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            bufferSize,
        )
        val echo = if (AcousticEchoCanceler.isAvailable()) AcousticEchoCanceler.create(record.audioSessionId) else null
        echo?.enabled = true
        val noise = if (NoiseSuppressor.isAvailable()) NoiseSuppressor.create(record.audioSessionId) else null
        noise?.enabled = true

        val job = launch(Dispatchers.Default) {
            val stream = recognizer.createStream()
            val pcm = ShortArray(CHUNK)
            val vadWindow = FloatArray(VAD_WINDOW)
            var vadFill = 0
            var talking = false
            var lastPartial = ""
            record.startRecording()
            while (isActive) {
                val n = record.read(pcm, 0, pcm.size)
                if (n <= 0) continue
                val samples = FloatArray(n) { pcm[it] / 32768f }
                for (sample in samples) {
                    vadWindow[vadFill++] = sample
                    if (vadFill == VAD_WINDOW) {
                        vad.acceptWaveform(vadWindow.copyOf())
                        vadFill = 0
                        val now = vad.isSpeechDetected()
                        if (now && !talking) trySend(Heard.SpeechStarted)
                        talking = now
                        while (!vad.empty()) vad.pop()
                    }
                }
                stream.acceptWaveform(samples, SAMPLE_RATE)
                while (recognizer.isReady(stream)) recognizer.decode(stream)
                val text = recognizer.getResult(stream).text.trim()
                if (text.isNotEmpty() && text != lastPartial) {
                    lastPartial = text
                    trySend(Heard.Partial(text.lowercase()))
                }
                if (recognizer.isEndpoint(stream)) {
                    if (text.isNotEmpty()) trySend(Heard.Final(text.lowercase()))
                    recognizer.reset(stream)
                    lastPartial = ""
                }
            }
            stream.release()
        }
        awaitClose {
            job.cancel()
            runCatching { record.stop() }
            record.release()
            echo?.release()
            noise?.release()
            vad.release()
            recognizer.release()
        }
    }.flowOn(Dispatchers.Default)

    private companion object {
        const val SAMPLE_RATE = 16_000
        const val CHUNK = 1_600 // 100 ms
        const val VAD_WINDOW = 512
    }
}
