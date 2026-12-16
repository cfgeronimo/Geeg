package app.geeg.call

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder

/** Where a call's 16 kHz mono audio comes from: the real microphone, or a WAV file for the hearing test. */
interface Mic {
    fun start()

    /** Fills [pcm] and returns how many samples were read; -1 at the end of a file. */
    fun read(pcm: ShortArray): Int

    fun release()
}

/**
 * The phone's microphone. VOICE_COMMUNICATION keeps the echo canceller on, needed on the
 * loudspeaker. The noise suppressor is left off: it smears consonants and recognisers do better without.
 */
class PhoneMic : Mic {
    private var record: AudioRecord? = null
    private var echo: AcousticEchoCanceler? = null

    @SuppressLint("MissingPermission")
    override fun start() {
        val bufferSize = maxOf(
            AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT),
            // Room for 10 s, so audio is never dropped while an utterance is being recognised.
            SAMPLE_RATE * 2 * 10,
        )
        val r = AudioRecord(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            bufferSize,
        )
        if (r.state != AudioRecord.STATE_INITIALIZED) {
            r.release()
            throw IllegalStateException("The microphone could not be opened.")
        }
        echo = if (AcousticEchoCanceler.isAvailable()) AcousticEchoCanceler.create(r.audioSessionId) else null
        echo?.enabled = true
        r.startRecording()
        record = r
    }

    // A read error is retried, as before; only the end of a file ends hearing.
    override fun read(pcm: ShortArray): Int = maxOf(record?.read(pcm, 0, pcm.size) ?: 0, 0)

    override fun release() {
        record?.let { runCatching { it.stop() }; it.release() }
        record = null
        echo?.release()
        echo = null
    }

    companion object {
        const val SAMPLE_RATE = 16_000
    }
}

/**
 * Plays a 16 kHz mono 16-bit WAV file as if it were the microphone, at real-time pace, then
 * [tailMs] of silence so the end of the last sentence can be detected. Used by the hearing test.
 */
class WavMic(private val file: File, private val tailMs: Int = 2_500, private val realTime: Boolean = true) : Mic {
    private var samples = ShortArray(0)
    private var pos = 0
    private var startedAt = 0L

    /** When the file's speech has all been fed, in System.nanoTime(), or 0 before that. */
    @Volatile var audioEndedAt: Long = 0L
        private set

    override fun start() {
        samples = readWav(file)
        pos = 0
        startedAt = System.nanoTime()
    }

    override fun read(pcm: ShortArray): Int {
        val total = samples.size + PhoneMic.SAMPLE_RATE * tailMs / 1000
        if (pos >= total) return -1
        val n = minOf(pcm.size, total - pos)
        for (i in 0 until n) pcm[i] = if (pos + i < samples.size) samples[pos + i] else 0
        pos += n
        if (pos >= samples.size && audioEndedAt == 0L) audioEndedAt = System.nanoTime()
        if (realTime) {
            val dueNanos = startedAt + pos * 1_000_000_000L / PhoneMic.SAMPLE_RATE
            val wait = (dueNanos - System.nanoTime()) / 1_000_000
            if (wait > 0) Thread.sleep(wait)
        }
        return n
    }

    override fun release() = Unit

    companion object {
        /** Reads a PCM WAV file's samples; it must be 16 kHz, mono, 16-bit. */
        fun readWav(file: File): ShortArray {
            RandomAccessFile(file, "r").use { raf ->
                val bytes = ByteArray(raf.length().toInt())
                raf.readFully(bytes)
                val buf = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
                require(String(bytes, 0, 4) == "RIFF" && String(bytes, 8, 4) == "WAVE") { "${file.name} is not a WAV file" }
                var at = 12
                var channels = 0
                var rate = 0
                var bits = 0
                while (at + 8 <= bytes.size) {
                    val id = String(bytes, at, 4)
                    val size = buf.getInt(at + 4)
                    val body = at + 8
                    when (id) {
                        "fmt " -> {
                            channels = buf.getShort(body + 2).toInt()
                            rate = buf.getInt(body + 4)
                            bits = buf.getShort(body + 14).toInt()
                        }
                        "data" -> {
                            require(channels == 1 && rate == PhoneMic.SAMPLE_RATE && bits == 16) {
                                "${file.name} must be 16 kHz mono 16-bit (is $rate Hz, $channels ch, $bits bit)"
                            }
                            val n = minOf(size, bytes.size - body) / 2
                            return ShortArray(n) { buf.getShort(body + it * 2) }
                        }
                    }
                    at = body + size + (size and 1)
                }
                error("${file.name} has no audio data")
            }
        }
    }
}
