package app.geeg.call

import android.content.Context
import audio.soniqo.speech.ModelManager
import audio.soniqo.speech.PipelineMode
import audio.soniqo.speech.SpeechConfig
import audio.soniqo.speech.SpeechEvent
import audio.soniqo.speech.SpeechPipeline
import audio.soniqo.speech.SttModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Hears cfg with speech-android (soniqo, Apache-2.0): Parakeet-EOU 120M writes the words while cfg
 * talks and spots the end of a sentence itself, and Smart Turn checks each pause to tell "done
 * talking" from "thinking mid-sentence". Only its hearing is used (transcribe-only mode); Geeg's
 * own brain and voice do the rest.
 *
 * Its files (~500 MB with the voice it also fetches) download once from Hugging Face on first use,
 * then everything runs offline. A switch on the call screen picks it; Geeg's own hearing
 * ([SegmentEars]) stays the default until the N30 hearing test says otherwise.
 */
class SoniqoEars(
    private val context: Context,
    private val useNnapi: Boolean = false,
    private val micFactory: () -> Mic = { PhoneMic() },
) : Ears {

    override fun hear(): Flow<Heard> = callbackFlow {
        val started = System.nanoTime()
        val dir = files(context)
        val pipeline = SpeechPipeline(
            SpeechConfig(
                modelDir = dir,
                useNnapi = useNnapi,
                sttModel = SttModel.PARAKEET_EOU,
                pipelineMode = PipelineMode.TRANSCRIBE_ONLY,
                emitPartialTranscriptions = true,
                enableSmartTurn = true,
                turnCompletionThreshold = TURN_DONE,
                turnCompletionMaxSilenceSec = MAX_SILENCE,
            ),
        )
        pipeline.nnapiFallbackReason?.let { CallLog.info("soniqo: NNAPI not used: $it") }
        CallLog.info("ears: soniqo (nnapi=$useNnapi) ready after ${CallLog.since(started)} ms")

        val events = launch {
            pipeline.events.collect { event ->
                when (event) {
                    is SpeechEvent.SpeechStarted -> trySend(Heard.SpeechStarted)
                    is SpeechEvent.PartialTranscription ->
                        event.text.trim().takeIf { it.isNotEmpty() }?.let { trySend(Heard.Partial(it)) }
                    is SpeechEvent.TranscriptionCompleted -> {
                        val text = event.text.trim()
                        CallLog.info("heard (soniqo, stt ${event.sttMs.toLong()} ms): \"$text\"")
                        if (text.isNotEmpty()) trySend(Heard.Final(text))
                        pipeline.resumeListening()
                    }
                    is SpeechEvent.Error -> CallLog.problem("soniqo: ${event.message}")
                    else -> Unit
                }
            }
        }
        val mic = micFactory()
        pipeline.start()
        val feed = launch(Dispatchers.Default) {
            val pcm = ShortArray(CHUNK)
            mic.start()
            while (isActive) {
                val n = mic.read(pcm)
                if (n < 0) break
                if (n == 0) continue
                pipeline.pushAudio(FloatArray(n) { pcm[it] / 32768f })
            }
            // A file has ended (the hearing test): finish the flow.
            this@callbackFlow.close()
        }
        awaitClose {
            feed.cancel()
            events.cancel()
            mic.release()
            runCatching { pipeline.stop() }
            runCatching { pipeline.close() }
        }
    }.flowOn(Dispatchers.Default)

    companion object {
        private const val CHUNK = 512 // 32 ms, the frame size its VAD works in
        private const val TURN_DONE = 0.5f
        private const val MAX_SILENCE = 1.5f

        /** Downloads its files the first time (needs the internet once); returns their folder. */
        suspend fun files(context: Context): String =
            ModelManager.ensureModels(context, sttModel = SttModel.PARAKEET_EOU, enableSmartTurn = true)
    }
}
