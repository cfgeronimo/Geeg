package app.geeg.call

import android.os.Bundle
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.lifecycle.lifecycleScope
import app.geeg.GeegApplication
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Runs the [HearingTest] on the phone. Not in the app's menus; started over adb (root):
 *   su -c am start -n app.geeg/.call.HearingTestActivity --es engines geeg,soniqo,soniqo-nnapi
 * The clips go in `<app files>/bench/`. Watch with `adb logcat -s GeegCall`; results in bench/results.txt.
 */
class HearingTestActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val text = TextView(this).apply { setPadding(32, 32, 32, 32); textSize = 13f }
        setContentView(ScrollView(this).apply { addView(text) })
        val engines = (intent.getStringExtra("engines") ?: "geeg,soniqo").split(',').map { it.trim() }.filter { it.isNotEmpty() }
        val models = (application as GeegApplication).container.callModels
        val bench = File(getExternalFilesDir(null), "bench").apply { mkdirs() }
        val test = HearingTest(bench) { line -> CallLog.info(line); runOnUiThread { text.append(line + "\n") } }
        lifecycleScope.launch {
            try {
                if (test.clips().isEmpty()) {
                    text.text = "No clips: put .wav files (16 kHz mono) and matching .txt files in ${bench.path}"
                    return@launch
                }
                val runs = withContext(Dispatchers.Default) {
                    engines.flatMap { engine ->
                        when (engine) {
                            "geeg" -> test.run("geeg-${models.hearing}") { mic -> SegmentEars(models) { mic } }
                            "soniqo" -> {
                                SoniqoEars.files(this@HearingTestActivity) // download first, so it isn't timed
                                test.run("soniqo-cpu") { mic -> SoniqoEars(this@HearingTestActivity, useNnapi = false) { mic } }
                            }
                            "soniqo-nnapi" -> {
                                SoniqoEars.files(this@HearingTestActivity)
                                test.run("soniqo-nnapi") { mic -> SoniqoEars(this@HearingTestActivity, useNnapi = true) { mic } }
                            }
                            else -> emptyList<HearingTest.Run>().also { CallLog.problem("hearing test: unknown engine $engine") }
                        }
                    }
                }
                val report = withContext(Dispatchers.IO) { test.report(runs) }
                CallLog.info("hearing test done\n$report")
                text.append("\nDONE\n" + HearingTest.summary(runs).joinToString("\n"))
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                CallLog.problem("hearing test failed", e)
                text.append("\nFAILED: ${e.message}")
            }
        }
    }
}
