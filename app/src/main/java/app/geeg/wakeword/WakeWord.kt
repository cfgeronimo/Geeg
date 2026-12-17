package app.geeg.wakeword

import android.content.Context
import android.content.Intent
import android.os.Build
import java.io.File
import kotlinx.coroutines.flow.MutableStateFlow

/**
 * Phase 3: "Hey Geeg" wakes Geeg with the screen locked, fully offline.
 *
 * It uses sherpa-onnx's keyword spotter (already in the app, Apache-2.0): a 3.3M-parameter
 * zipformer that listens for any phrase written as its word pieces, so "Hey Geeg" needs no training.
 * The roadmap's first plan, an openWakeWord model trained on the laptop, can replace it later if
 * this one misses too often or wakes by mistake.
 *
 * Files in `<app files>/wakeword/`, from sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01:
 * encoder/decoder/joiner `-epoch-12-avg-2-chunk-16-left-64.int8.onnx` and tokens.txt (~6 MB).
 *
 * Remove: switch it off (the service stops), then delete `app.geeg.wakeword`, the service in the
 * manifest and the wakeword folder.
 */
object WakeWord {
    private const val PREFS = "geeg_wakeword"
    private const val KEY_ON = "on"

    /**
     * The phrases, as the model's word pieces (from its bpe.model), all reported as HEY_GEEG.
     * Spellings cover how "Geeg" may be heard. `:1.5` boosts a phrase, `#0.25` is its threshold
     * (lower wakes more easily). Tune these on the phone.
     */
    const val KEYWORDS =
        "▁HE Y ▁G E E G :1.5 #0.25 @HEY_GEEG/" +
            "▁HE Y ▁G E E K :1.5 #0.3 @HEY_GEEG/" +
            "▁O K ▁G E E G :1.5 #0.25 @HEY_GEEG"

    /** True while a call has the microphone, so the wake word stops listening. Set by the call. */
    val callActive = MutableStateFlow(false)

    /** True for a short while after a wake, while the call opens and takes the microphone. */
    val waking = MutableStateFlow(false)

    fun dir(context: Context) = File(context.getExternalFilesDir(null), "wakeword")

    fun files(dir: File) = WakeWordFiles(dir)

    fun isOn(context: Context): Boolean =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY_ON, false)

    /**
     * Starts listening again when the switch is on but nothing listens: an app update or a reboot
     * stops the service, and only the switch started it (0.5 live check). Called when Geeg opens
     * (the power-button call opens it too); Android won't start the mic from the background.
     */
    fun resume(context: Context) {
        if (!isOn(context)) return
        runCatching {
            val intent = Intent(context, WakeWordService::class.java)
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(intent) else context.startService(intent)
        }
    }

    /** Switches the wake word on or off. Call while Geeg is open: Android won't start the mic from the background. */
    fun set(context: Context, on: Boolean) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(KEY_ON, on).apply()
        val intent = Intent(context, WakeWordService::class.java)
        if (on) {
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(intent) else context.startService(intent)
        } else {
            context.stopService(intent)
        }
    }
}

/** Where the keyword model's files are, and whether they are all there. */
class WakeWordFiles(val dir: File) {
    val encoder = File(dir, "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx")
    val decoder = File(dir, "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx")
    val joiner = File(dir, "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx")
    val tokens = File(dir, "tokens.txt")

    /** sherpa-onnx will not create a keyword spotter without a keywords file, even when the phrases come with the stream. */
    val keywords = File(dir, "keywords.txt")

    val ready: Boolean get() = listOf(encoder, decoder, joiner, tokens).all { it.isFile }

    /** Writes [phrases] (as in [WakeWord.KEYWORDS], separated by "/") to [keywords], one per line. */
    fun writeKeywords(phrases: String = WakeWord.KEYWORDS) {
        val text = phrases.split('/').map { it.trim() }.filter { it.isNotEmpty() }.joinToString("\n", postfix = "\n")
        if (!keywords.isFile || keywords.readText() != text) keywords.writeText(text)
    }
}

/** Ignores a second wake within [gapMs] of the last one, so one "Hey Geeg" opens one call. */
class WakeDebounce(private val gapMs: Long = 3_000) {
    private var last = Long.MIN_VALUE / 2

    fun accept(nowMs: Long): Boolean {
        if (nowMs - last < gapMs) return false
        last = nowMs
        return true
    }
}
